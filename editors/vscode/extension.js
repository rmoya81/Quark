// Quark for VS Code: a chat view that drives `quark acp` (Agent Client Protocol over stdio),
// the same agent Zed, JetBrains IDEs and Neovim use. Everything Quark does (tools, approvals,
// sessions, models) lives in Quark; this file only starts it, shows what it says and answers
// its requests: approvals, and reading/writing files through VS Code so edits land in open
// editors and include unsaved changes.
//
// No dependencies and no build step on purpose: it is small, and nothing here should need
// upkeep when Quark gains features.

"use strict";

const vscode = require("vscode");
const { spawn } = require("child_process");
const path = require("path");
const { AcpConnection, AcpError, sliceLines } = require("./acp");

const AUTH_REQUIRED = -32000;
const DIFF_SCHEME = "quark-diff";

let chat;

function activate(context) {
  const log = vscode.window.createOutputChannel("Quark");
  const diffs = new DiffStore();
  chat = new QuarkChat(context, log, diffs);
  context.subscriptions.push(
    log,
    vscode.workspace.registerTextDocumentContentProvider(DIFF_SCHEME, diffs),
    vscode.window.registerWebviewViewProvider("quark.chat", chat, {
      webviewOptions: { retainContextWhenHidden: true },
    }),
    vscode.commands.registerCommand("quark.newConversation", () => chat.guard(() => chat.newConversation())),
    vscode.commands.registerCommand("quark.openConversation", () => chat.guard(() => chat.pickConversation())),
    vscode.commands.registerCommand("quark.askAboutSelection", () => chat.guard(() => chat.attachSelection())),
    vscode.commands.registerCommand("quark.stop", () => chat.guard(() => chat.stop())),
    vscode.commands.registerCommand("quark.restart", () => chat.guard(() => chat.restart())),
    vscode.commands.registerCommand("quark.showLog", () => log.show()),
    { dispose: () => chat.dispose() },
  );
  // For the end-to-end test only.
  return { chat };
}

function deactivate() {
  if (chat) chat.dispose();
}

/** Old and new text of each change, served to VS Code's diff editor. */
class DiffStore {
  constructor() {
    this.texts = new Map();
    this.count = 0;
  }
  add(file, oldText, newText) {
    const key = String(++this.count);
    const name = encodeURIComponent(path.basename(file));
    const left = vscode.Uri.from({ scheme: DIFF_SCHEME, path: `/${key}/before/${name}` });
    const right = vscode.Uri.from({ scheme: DIFF_SCHEME, path: `/${key}/after/${name}` });
    this.texts.set(left.toString(), oldText || "");
    this.texts.set(right.toString(), newText || "");
    return { key, file, left, right, created: oldText == null };
  }
  provideTextDocumentContent(uri) {
    return this.texts.get(uri.toString()) || "";
  }
}

class QuarkChat {
  constructor(context, log, diffs) {
    this.context = context;
    this.log = log;
    this.diffs = diffs;
    this.view = undefined;
    this.conn = undefined;
    this.starting = undefined;
    this.sessionId = undefined;
    this.cwd = undefined;
    this.busy = false;
    this.changes = new Map(); // key -> diff entry
    this.permissions = new Map(); // key -> resolve
    this.permissionCount = 0;
    this.pendingAttachments = [];
  }

  // -- the view ---------------------------------------------------------------------------

  resolveWebviewView(view) {
    this.view = view;
    const media = vscode.Uri.joinPath(this.context.extensionUri, "media");
    view.webview.options = { enableScripts: true, localResourceRoots: [media] };
    view.webview.html = this.html(view.webview, media);
    view.webview.onDidReceiveMessage((message) => this.onMessage(message));
    view.onDidDispose(() => {
      this.view = undefined;
    });
  }

  html(webview, media) {
    const nonce = [...Array(32)].map(() => Math.floor(Math.random() * 36).toString(36)).join("");
    const script = webview.asWebviewUri(vscode.Uri.joinPath(media, "chat.js"));
    const style = webview.asWebviewUri(vscode.Uri.joinPath(media, "chat.css"));
    return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src ${webview.cspSource}; script-src 'nonce-${nonce}';">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link href="${style}" rel="stylesheet">
<title>Quark</title>
</head>
<body>
<header id="bar">
  <select id="mode" title="Mode" aria-label="Mode"></select>
  <select id="model" title="Model" aria-label="Model"></select>
  <span id="usage" title="Context used"></span>
</header>
<main id="log" aria-live="polite"></main>
<footer>
  <div id="attachments"></div>
  <textarea id="input" rows="3" placeholder="Ask Quark… (Enter to send, Shift+Enter for a new line, / for commands)"></textarea>
  <div id="actions">
    <span id="status"></span>
    <button id="stop" class="secondary" hidden>Stop</button>
    <button id="send">Send</button>
  </div>
</footer>
<script nonce="${nonce}" src="${script}"></script>
</body>
</html>`;
  }

  post(message) {
    if (this.view) this.view.webview.postMessage(message);
  }

  onMessage(message) {
    return this.guard(async () => {
      switch (message.type) {
        case "ready":
          await this.ensureSession();
          break;
        case "send":
          await this.prompt(message.text);
          break;
        case "stop":
          this.stop();
          break;
        case "permission":
          this.answerPermission(message.key, message.optionId);
          break;
        case "openDiff":
          await this.openDiff(message.key);
          break;
        case "openFile":
          await this.openFile(message.path, message.line);
          break;
        case "config":
          await this.setConfig(message.id, message.value);
          break;
        case "removeAttachment":
          this.pendingAttachments.splice(message.index, 1);
          this.postAttachments();
          break;
        case "restart":
          await this.restart();
          break;
        case "setup":
          this.runSetup();
          break;
        case "showLog":
          this.log.show();
          break;
      }
    });
  }

  async guard(action) {
    try {
      await action();
    } catch (err) {
      // When Quark itself stopped, the "stopped" notice already says why.
      if (this.conn && this.conn.alive) this.showError(err);
    }
  }

  showError(err) {
    const text = err instanceof AcpError ? err.message : String((err && err.message) || err);
    this.log.appendLine(`Error: ${text}`);
    const setup = err instanceof AcpError && err.code === AUTH_REQUIRED;
    this.post({ type: "error", text, setup });
  }

  // -- the agent process ------------------------------------------------------------------

  workspaceFolder() {
    const editor = vscode.window.activeTextEditor;
    const folder =
      (editor && vscode.workspace.getWorkspaceFolder(editor.document.uri)) ||
      (vscode.workspace.workspaceFolders || [])[0];
    return folder && folder.uri.scheme === "file" ? folder.uri.fsPath : undefined;
  }

  connect() {
    if (this.conn && this.conn.alive) return Promise.resolve(this.conn);
    if (this.starting) return this.starting;
    this.starting = this.start().finally(() => {
      this.starting = undefined;
    });
    return this.starting;
  }

  async start() {
    const settings = vscode.workspace.getConfiguration("quark");
    const command = settings.get("path") || "quark";
    const args = [...(settings.get("args") || []), "acp"];
    const cwd = this.workspaceFolder();
    this.log.appendLine(`Starting: ${command} ${args.join(" ")}`);
    const child = spawn(command, args, { cwd, stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
    const conn = new AcpConnection(child, (line) => this.log.appendLine(line));
    conn.onRequest("session/request_permission", (params) => this.askPermission(params));
    conn.onRequest("fs/read_text_file", (params) => readTextFile(params));
    conn.onRequest("fs/write_text_file", (params) => this.writeTextFile(params));
    conn.onNotification("session/update", (params) => this.onUpdate(params));
    conn.onExit((code, error) => {
      if (this.conn !== conn) return;
      this.sessionId = undefined;
      this.setBusy(false);
      for (const resolve of this.permissions.values()) resolve(null);
      this.permissions.clear();
      let text;
      if (error && error.code === "ENOENT") {
        text = `Couldn't find \`${command}\`. Install Quark (pipx install quark-ai) or set "quark.path" to the full path of the quark command.`;
      } else {
        text = `Quark stopped${error ? `: ${error.message}` : code != null ? ` (exit code ${code})` : ""}.`;
      }
      this.log.appendLine(text);
      this.post({ type: "stopped", text });
    });
    this.conn = conn;
    const init = await conn.request("initialize", {
      protocolVersion: 1,
      clientCapabilities: { fs: { readTextFile: true, writeTextFile: true }, terminal: false },
      clientInfo: { name: "quark-vscode", title: "Quark for VS Code", version: this.context.extension.packageJSON.version },
    });
    this.agentInfo = init.agentInfo || {};
    this.log.appendLine(`Connected to ${this.agentInfo.title || "agent"} ${this.agentInfo.version || ""}`);
    return conn;
  }

  async ensureSession() {
    if (this.sessionId && this.conn && this.conn.alive) return this.sessionId;
    const cwd = this.workspaceFolder();
    if (!cwd) {
      this.post({ type: "notice", text: "Open a folder to use Quark: it works on the files of the open folder." });
      return undefined;
    }
    const conn = await this.connect();
    const result = await conn.request("session/new", { cwd, mcpServers: [] });
    this.cwd = cwd;
    this.sessionId = result.sessionId;
    this.post({ type: "reset" });
    this.applySetup(result);
    return this.sessionId;
  }

  applySetup(result) {
    if (result.configOptions) this.post({ type: "config", options: result.configOptions });
    else if (result.modes) {
      this.post({
        type: "config",
        options: [
          {
            id: "mode",
            currentValue: result.modes.currentModeId,
            options: (result.modes.availableModes || []).map((m) => ({ value: m.id, name: m.name, description: m.description })),
          },
        ],
      });
    }
  }

  async newConversation() {
    await this.reveal();
    if (this.busy) this.stop();
    if (this.sessionId && this.conn && this.conn.alive) {
      this.conn.request("session/close", { sessionId: this.sessionId }).catch(() => {});
    }
    this.sessionId = undefined;
    await this.ensureSession();
  }

  async pickConversation() {
    const conn = await this.connect();
    const cwd = this.workspaceFolder();
    if (!cwd) return;
    const { sessions } = await conn.request("session/list", { cwd });
    if (!sessions || !sessions.length) {
      vscode.window.showInformationMessage("No saved Quark conversations for this folder yet.");
      return;
    }
    const pick = await vscode.window.showQuickPick(
      sessions.map((s) => ({
        label: s.title || s.sessionId,
        description: s.updatedAt ? new Date(s.updatedAt).toLocaleString() : "",
        detail: s.sessionId,
        id: s.sessionId,
      })),
      { placeHolder: "Open a previous conversation (also usable from `quark tui --session …`)" },
    );
    if (!pick) return;
    await this.reveal();
    if (this.busy) this.stop();
    this.sessionId = undefined;
    this.post({ type: "reset" });
    // The history arrives as session/update notifications before the answer.
    this.loading = pick.id;
    try {
      const result = await conn.request("session/load", { sessionId: pick.id, cwd, mcpServers: [] });
      this.sessionId = pick.id;
      this.cwd = cwd;
      this.applySetup(result);
    } finally {
      this.loading = undefined;
    }
  }

  async restart() {
    const old = this.conn;
    this.conn = undefined;
    this.sessionId = undefined;
    if (old) old.dispose();
    this.post({ type: "reset" });
    await this.ensureSession();
  }

  runSetup() {
    const settings = vscode.workspace.getConfiguration("quark");
    const terminal = vscode.window.createTerminal({ name: "Quark setup" });
    const quote = (s) => (/[\s"']/.test(s) ? JSON.stringify(s) : s);
    terminal.sendText([settings.get("path") || "quark", ...(settings.get("args") || []), "init"].map(quote).join(" "));
    terminal.show();
    this.post({ type: "notice", text: "When `quark init` has finished in the terminal, press Restart." , restart: true });
  }

  async reveal() {
    if (!this.view) await vscode.commands.executeCommand("quark.chat.focus");
    else this.view.show(true);
  }

  dispose() {
    if (this.conn) this.conn.dispose();
    this.conn = undefined;
  }

  // -- prompts ----------------------------------------------------------------------------

  async prompt(text) {
    text = (text || "").trim();
    const attachments = this.pendingAttachments;
    if (!text && !attachments.length) return;
    if (this.busy) return;
    const sessionId = await this.ensureSession();
    if (!sessionId) return;
    this.pendingAttachments = [];
    this.postAttachments();
    this.post({ type: "user", text, attachments: attachments.map((a) => a.label) });
    const prompt = [];
    if (text) prompt.push({ type: "text", text });
    for (const a of attachments) prompt.push(a.block);
    this.setBusy(true);
    try {
      const result = await this.conn.request("session/prompt", { sessionId, prompt });
      const reason = result && result.stopReason;
      if (reason && reason !== "end_turn") this.post({ type: "end", reason });
    } finally {
      this.setBusy(false);
    }
  }

  setBusy(busy) {
    this.busy = busy;
    this.post({ type: "busy", busy });
  }

  stop() {
    if (this.conn && this.sessionId && this.busy) {
      this.conn.notify("session/cancel", { sessionId: this.sessionId });
    }
    for (const [key, resolve] of this.permissions) {
      resolve({ outcome: "cancelled" });
      this.post({ type: "permissionDone", key });
    }
    this.permissions.clear();
  }

  async attachSelection() {
    const editor = vscode.window.activeTextEditor;
    if (!editor) return;
    const doc = editor.document;
    const selection = editor.selection;
    const whole = selection.isEmpty;
    const text = whole ? doc.getText() : doc.getText(selection);
    const name = vscode.workspace.asRelativePath(doc.uri, false);
    const label = whole ? name : `${name}:${selection.start.line + 1}-${selection.end.line + 1}`;
    let uri = doc.uri.toString();
    if (!whole) uri += `#L${selection.start.line + 1}-${selection.end.line + 1}`;
    this.pendingAttachments.push({
      label,
      block: { type: "resource", resource: { uri, mimeType: "text/plain", text } },
    });
    await this.reveal();
    this.postAttachments();
    this.post({ type: "focus" });
  }

  postAttachments() {
    this.post({ type: "attachments", labels: this.pendingAttachments.map((a) => a.label) });
  }

  async setConfig(id, value) {
    if (!this.sessionId) return;
    const result = await this.conn.request("session/set_config_option", { sessionId: this.sessionId, configId: id, value });
    if (result && result.configOptions) this.post({ type: "config", options: result.configOptions });
  }

  // -- what Quark says --------------------------------------------------------------------

  onUpdate(params) {
    const sid = params.sessionId;
    if (sid !== this.sessionId && sid !== this.loading) return;
    const u = params.update || {};
    switch (u.sessionUpdate) {
      case "agent_message_chunk":
      case "agent_thought_chunk":
      case "user_message_chunk": {
        const c = u.content || {};
        if (c.type === "text") this.post({ type: "chunk", kind: u.sessionUpdate.split("_")[0], text: c.text });
        break;
      }
      case "tool_call":
      case "tool_call_update":
        this.onToolCall(u);
        break;
      case "current_mode_update":
        this.post({ type: "mode", value: u.currentModeId });
        break;
      case "config_option_update":
        this.post({ type: "config", options: u.configOptions });
        break;
      case "usage_update":
        this.post({ type: "usage", used: u.used, size: u.size });
        break;
      case "available_commands_update":
        this.post({ type: "commands", commands: u.availableCommands || [] });
        break;
      case "session_info_update":
        if (u.title && this.view) this.view.description = u.title;
        break;
    }
  }

  onToolCall(u) {
    const message = { type: "tool", id: u.toolCallId, status: u.status };
    if (u.title) message.title = u.title;
    if (u.kind) message.kind = u.kind;
    if (u.locations) message.locations = u.locations;
    if (Array.isArray(u.content)) {
      const texts = [];
      const changes = [];
      for (const item of u.content) {
        if (item.type === "diff") {
          const entry = this.diffs.add(item.path, item.oldText, item.newText);
          this.changes.set(entry.key, entry);
          changes.push({ key: entry.key, path: vscode.workspace.asRelativePath(item.path, false), ...lineCounts(item.oldText, item.newText) });
          if (vscode.workspace.getConfiguration("quark").get("openDiffs")) this.openDiff(entry.key);
        } else if (item.type === "content" && item.content && item.content.type === "text") {
          texts.push(item.content.text);
        }
      }
      message.text = texts.join("\n\n");
      message.changes = changes;
    }
    this.post(message);
  }

  async openDiff(key) {
    const entry = this.changes.get(key);
    if (!entry) return;
    const name = path.basename(entry.file);
    await vscode.commands.executeCommand("vscode.diff", entry.left, entry.right, `${name} (Quark's change)`, { preview: true });
  }

  async openFile(file, line) {
    const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(file));
    const options = {};
    if (line) {
      const pos = new vscode.Position(Math.max(0, line - 1), 0);
      options.selection = new vscode.Range(pos, pos);
    }
    await vscode.window.showTextDocument(doc, options);
  }

  // -- what Quark asks ------------------------------------------------------------------------

  askPermission(params) {
    const key = String(++this.permissionCount);
    const call = params.toolCall || {};
    const detail = ((call.content || []).find((c) => c.type === "content") || {}).content;
    const options = params.options || [];
    return new Promise((resolve) => {
      this.permissions.set(key, (outcome) => resolve({ outcome: outcome || { outcome: "cancelled" } }));
      this.post({
        type: "permission",
        key,
        toolCallId: call.toolCallId,
        title: call.title,
        text: detail && detail.text,
        options: options.map((o) => ({ id: o.optionId, name: o.name, kind: o.kind })),
      });
      // Also as a notification, for when the chat is hidden: whichever is answered first wins.
      if (!this.view || !this.view.visible) {
        const question = (detail && detail.text ? detail.text.split("\n")[0] : call.title) || "Quark asks for permission";
        vscode.window.showWarningMessage(`Quark: ${question}`, ...options.map((o) => o.name)).then((picked) => {
          const option = options.find((o) => o.name === picked);
          if (option) this.answerPermission(key, option.optionId);
        });
      }
    });
  }

  answerPermission(key, optionId) {
    const resolve = this.permissions.get(key);
    if (!resolve) return;
    this.permissions.delete(key);
    resolve({ outcome: "selected", optionId });
    this.post({ type: "permissionDone", key, optionId });
  }

  async writeTextFile(params) {
    const uri = vscode.Uri.file(params.path);
    const open = vscode.workspace.textDocuments.find((d) => d.uri.toString() === uri.toString());
    if (open) {
      // Through the editor: the change lands in the open buffer (and its undo history).
      const edit = new vscode.WorkspaceEdit();
      edit.replace(uri, new vscode.Range(0, 0, open.lineCount, 0), params.content);
      if (!(await vscode.workspace.applyEdit(edit))) throw new AcpError(-32603, `VS Code refused the edit to ${params.path}`);
      // Saved, so Quark's own tools (and the diff it reports) see the same text on disk.
      if (!(await open.save())) throw new AcpError(-32603, `Couldn't save ${params.path}`);
    } else {
      await vscode.workspace.fs.createDirectory(vscode.Uri.file(path.dirname(params.path)));
      await vscode.workspace.fs.writeFile(uri, Buffer.from(params.content, "utf8"));
    }
    return null;
  }
}

/** The editor's text for a file: an open buffer (unsaved changes included), else the disk. */
async function readTextFile(params) {
  const uri = vscode.Uri.file(params.path);
  const open = vscode.workspace.textDocuments.find((d) => d.uri.toString() === uri.toString());
  let text;
  if (open) {
    text = open.getText();
  } else {
    try {
      text = Buffer.from(await vscode.workspace.fs.readFile(uri)).toString("utf8");
    } catch (err) {
      throw new AcpError(-32002, `Can't read ${params.path}: ${err.message}`);
    }
  }
  return { content: sliceLines(text, params.line, params.limit) };
}

function lineCounts(oldText, newText) {
  const a = oldText ? oldText.split("\n") : [];
  const b = newText ? newText.split("\n") : [];
  // A quick count for the label, not a real diff: lines only in one side.
  const count = new Map();
  for (const line of a) count.set(line, (count.get(line) || 0) + 1);
  let added = 0;
  for (const line of b) {
    const n = count.get(line) || 0;
    if (n > 0) count.set(line, n - 1);
    else added++;
  }
  let removed = 0;
  for (const n of count.values()) removed += n;
  return { added, removed, created: oldText == null };
}

module.exports = { activate, deactivate };
