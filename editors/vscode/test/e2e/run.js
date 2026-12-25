// End-to-end test in a real VS Code, driven with Playwright, against a real `quark acp` and the
// scripted model in mock_provider.py. Not part of CI (it downloads VS Code); run it by hand:
//
//   VSCODE=/path/to/VSCode-linux-x64/code QUARK=/path/to/quark xvfb-run -a node test/e2e/run.js [shots-dir]
//
// With VSIX=quark-vscode-<version>.vsix it first installs that file the way a user would
// (`code --install-extension`) and tests the installed copy instead of this folder.
//
// It opens a folder with hello.py, asks Quark to fix and run it, checks the edit went through
// the open editor (saved, not dirty), approves the command in the chat, opens the change in a
// diff editor and reopens the conversation from history.

"use strict";

const { _electron: electron } = require("playwright");
const { spawn, execFileSync } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const assert = require("assert");

const VSCODE = process.env.VSCODE;
const QUARK = process.env.QUARK || "quark";
const SHOTS = process.argv[2];
const PORT = 8767 + Math.floor(Math.random() * 1000);
const EXT = path.resolve(__dirname, "../..");
const VSIX = process.env.VSIX && path.resolve(process.env.VSIX);

async function webviewFrame(page) {
  for (let i = 0; i < 120; i++) {
    for (const frame of page.frames()) {
      try {
        if (await frame.$("#input")) return frame;
      } catch {
        // frame went away
      }
    }
    await page.waitForTimeout(500);
  }
  throw new Error("chat view not found");
}

async function shot(page, name) {
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, name) });
}

async function command(page, title) {
  await page.keyboard.press("Control+Shift+P");
  await page.waitForSelector(".quick-input-widget input", { state: "visible" });
  await page.keyboard.type(title);
  await page.waitForTimeout(500);
  await page.keyboard.press("Enter");
}

(async () => {
  assert(VSCODE, "set VSCODE to the code binary");
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "quark-vscode-e2e-"));
  const home = path.join(tmp, "home");
  const workspace = path.join(tmp, "project");
  const userData = path.join(tmp, "user-data");
  fs.mkdirSync(home);
  fs.mkdirSync(workspace);
  fs.mkdirSync(path.join(userData, "User"), { recursive: true });
  fs.writeFileSync(path.join(workspace, "hello.py"), 'print("Hello")\n');
  fs.writeFileSync(
    path.join(userData, "User", "settings.json"),
    JSON.stringify({
      "quark.path": QUARK,
      "quark.args": ["--model", "mock-large", "--shell-mode", "ask"],
      "workbench.startupEditor": "none",
      "security.workspace.trust.enabled": false,
      "chat.disableAIFeatures": true,
      "workbench.tips.enabled": false,
      "window.titleBarStyle": "custom",
      "telemetry.telemetryLevel": "off",
      "extensions.ignoreRecommendations": true,
      "update.mode": "none",
      "workbench.secondarySideBar.defaultVisibility": "hidden",
    }),
  );

  const extensionsDir = path.join(tmp, "extensions");
  if (VSIX) {
    const cli = path.join(path.dirname(VSCODE), "bin", "code");
    execFileSync(cli, ["--install-extension", VSIX, `--extensions-dir=${extensionsDir}`, `--user-data-dir=${userData}`, "--no-sandbox"], { stdio: "inherit" });
  }
  const mock = spawn("python3", [path.join(__dirname, "mock_provider.py"), String(PORT)], { stdio: "ignore" });
  const app = await electron.launch({
    executablePath: VSCODE,
    args: [
      workspace,
      ...(VSIX ? [] : [`--extensionDevelopmentPath=${EXT}`]),
      `--user-data-dir=${userData}`,
      `--extensions-dir=${extensionsDir}`,
      "--disable-workspace-trust",
      "--skip-welcome",
      "--skip-release-notes",
      "--disable-gpu",
      "--no-sandbox",
    ],
    env: {
      ...process.env,
      HOME: home,
      QUARK_PROVIDER: "custom",
      QUARK_BASE_URL: `http://127.0.0.1:${PORT}/v1`,
      CUSTOM_API_KEY: "test",
    },
  });
  let failed = false;
  try {
    const page = await app.firstWindow();
    await page.setViewportSize({ width: 1400, height: 860 }).catch(() => {});
    await page.waitForSelector(".monaco-workbench", { timeout: 60000 });
    await page.waitForTimeout(2000);

    // hello.py open in an editor, so the edit has to go through its buffer.
    await page.keyboard.press("Control+P");
    await page.keyboard.type("hello.py");
    await page.waitForTimeout(700);
    await page.keyboard.press("Enter");
    await page.waitForSelector(".monaco-editor .view-lines:has-text('Hello')");
    // An unsaved line: Quark must read the buffer and keep it.
    await page.keyboard.press("Control+End");
    await page.keyboard.type("# draft, not saved");
    await page.waitForSelector(".tab.dirty");

    await page.click(".activitybar [aria-label='Quark']");
    const chat = await webviewFrame(page);
    await chat.waitForSelector("#mode option", { state: "attached", timeout: 30000 });
    assert.equal(await chat.$eval("#mode", (s) => s.value), "build");
    await chat.waitForSelector("#model option[value='mock-small']", { state: "attached", timeout: 15000 });
    assert.equal(await chat.$eval("#model", (s) => s.value), "mock-large");

    await chat.fill("#input", "Fix the greeting in hello.py and run it");
    await chat.press("#input", "Enter");

    // The command needs approval: the card shows the command and the edit is already done.
    await chat.waitForSelector(".permission button", { timeout: 30000 });
    assert.match(await chat.textContent(".permission"), /python3 hello\.py/);
    await chat.waitForSelector("button.change");
    assert.match(await chat.textContent("button.change"), /hello\.py \+1 −1/);
    assert.equal(fs.readFileSync(path.join(workspace, "hello.py"), "utf8"), 'print("Hello, world")\n# draft, not saved');
    await page.waitForSelector(".monaco-editor .view-lines:has-text('Hello, world')");
    assert.equal(await page.$(".tab.dirty"), null, "the edited editor should be saved, not dirty");
    await shot(page, "1-permiso.png");

    await chat.click(".permission button:has-text('Allow')");
    await chat.waitForSelector(".msg.agent table", { timeout: 30000 });
    await chat.waitForSelector("#stop[hidden]", { state: "attached" });
    const output = await chat.$$eval(".tool", (els) => els.map((e) => e.textContent));
    assert.ok(output.some((t) => /Run a command: python3 hello\.py.*✓/.test(t)), output.join("\n"));
    assert.match(await chat.textContent(".permission .answer"), /Allow/);
    await shot(page, "2-respuesta.png");

    await chat.click("button.change");
    await page.waitForSelector(".monaco-diff-editor", { timeout: 15000 });
    await page.waitForTimeout(800);
    await shot(page, "3-cambios.png");

    // Switching mode goes to Quark and stays.
    await chat.selectOption("#mode", "plan");
    await page.waitForTimeout(500);
    assert.equal(await chat.$eval("#mode", (s) => s.value), "plan");

    // A new conversation, then the old one back from history.
    await command(page, "Quark: New Conversation");
    await chat.waitForFunction(() => !document.querySelector(".msg"));
    await command(page, "Quark: Open Previous Conversation");
    await page.waitForSelector(".quick-input-widget .monaco-list-row", { timeout: 15000 });
    await page.waitForTimeout(500);
    await page.keyboard.press("Enter");
    await chat.waitForSelector(".msg.user", { timeout: 15000 });
    assert.match(await chat.textContent(".msg.user"), /Fix the greeting/);
    await chat.waitForSelector(".msg.agent table");

    // Ask about a selection.
    await page.keyboard.press("Control+P");
    await page.keyboard.type("hello.py");
    await page.waitForTimeout(700);
    await page.keyboard.press("Enter");
    await page.waitForTimeout(500);
    await page.keyboard.press("Control+A");
    await command(page, "Quark: Ask About Selection");
    await chat.waitForSelector("#attachments .chip", { timeout: 10000 });
    assert.match(await chat.textContent("#attachments .chip"), /hello\.py:1-2/);
    await shot(page, "4-historial-y-seleccion.png");
    // A quark command that doesn't exist: a clear message with Restart, not a hang.
    const settingsFile = path.join(userData, "User", "settings.json");
    const settings = JSON.parse(fs.readFileSync(settingsFile, "utf8"));
    fs.writeFileSync(settingsFile, JSON.stringify({ ...settings, "quark.path": path.join(tmp, "no-quark") }));
    await page.waitForTimeout(1500);
    await command(page, "Quark: Restart Quark");
    await chat.waitForSelector(".notice.error", { timeout: 15000 });
    assert.match(await chat.textContent(".notice.error"), /Couldn't find/);
    assert.equal((await chat.$$(".notice.error")).length, 1);
    await shot(page, "5-sin-quark.png");
    console.log("OK: chat, edit through the editor, diff, approval, history and selection all work");
  } catch (err) {
    failed = true;
    console.error(err);
    try {
      const page = await app.firstWindow();
      await page.screenshot({ path: path.join(SHOTS || tmp, "fallo.png") });
    } catch {
      // nothing to show
    }
  } finally {
    await app.close().catch(() => {});
    mock.kill();
  }
  process.exit(failed ? 1 : 0);
})();
