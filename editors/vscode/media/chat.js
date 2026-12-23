// The chat view. It only renders what the extension sends and passes clicks back; it never
// talks to Quark itself.
(function () {
  "use strict";
  const vscode = acquireVsCodeApi();
  const log = document.getElementById("log");
  const input = document.getElementById("input");
  const send = document.getElementById("send");
  const stop = document.getElementById("stop");
  const status = document.getElementById("status");
  const modeSelect = document.getElementById("mode");
  const modelSelect = document.getElementById("model");
  const usage = document.getElementById("usage");
  const attachments = document.getElementById("attachments");

  let current = null; // { kind, el, text } of the message being streamed
  let busy = false;
  let commands = [];
  const tools = new Map();
  const permissions = new Map();

  // -- small Markdown: escaped first, so nothing in a reply can become HTML --------------

  function escapeHtml(s) {
    return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }

  function inline(s) {
    return escapeHtml(s)
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>")
      .replace(/!?\[([^\]]*)\]\(([^)\s]+)\)/g, (m, text, url) => `<span class="link" title="${url}">${text || url}</span>`);
  }

  function markdown(src) {
    const out = [];
    const lines = src.split("\n");
    let i = 0;
    let list = null;
    const closeList = () => {
      if (list) out.push(`</${list}>`);
      list = null;
    };
    while (i < lines.length) {
      const line = lines[i];
      const fence = line.match(/^(\s*)(`{3,}|~{3,})(.*)$/);
      if (fence) {
        closeList();
        const marker = fence[2];
        const body = [];
        i++;
        while (i < lines.length && !lines[i].trimStart().startsWith(marker)) body.push(lines[i++]);
        i++;
        out.push(`<pre><code>${escapeHtml(body.join("\n"))}</code></pre>`);
        continue;
      }
      const heading = line.match(/^(#{1,6})\s+(.*)$/);
      const bullet = line.match(/^\s*[-*+]\s+(.*)$/);
      const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
      if (heading) {
        closeList();
        const level = Math.min(heading[1].length + 2, 6);
        out.push(`<h${level}>${inline(heading[2])}</h${level}>`);
      } else if (bullet || numbered) {
        const kind = bullet ? "ul" : "ol";
        if (list !== kind) {
          closeList();
          out.push(`<${kind}>`);
          list = kind;
        }
        out.push(`<li>${inline((bullet || numbered)[1])}</li>`);
      } else if (/^\s*>/.test(line)) {
        closeList();
        out.push(`<blockquote>${inline(line.replace(/^\s*>\s?/, ""))}</blockquote>`);
      } else if (/^\s*\|.*\|\s*$/.test(line)) {
        closeList();
        const rows = [];
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(lines[i++]);
        i--;
        const cells = (row) => row.trim().slice(1, -1).split("|").map((c) => c.trim());
        const html = rows
          .filter((row) => !/^\s*\|[\s:|-]+\|\s*$/.test(row))
          .map((row, n) => `<tr>${cells(row).map((c) => (n === 0 ? `<th>${inline(c)}</th>` : `<td>${inline(c)}</td>`)).join("")}</tr>`)
          .join("");
        out.push(`<table>${html}</table>`);
      } else if (!line.trim()) {
        closeList();
      } else {
        closeList();
        out.push(`<p>${inline(line)}</p>`);
      }
      i++;
    }
    closeList();
    return out.join("");
  }

  // -- the log ------------------------------------------------------------------------------

  function atBottom() {
    return log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  }

  function add(el) {
    const stick = atBottom();
    log.appendChild(el);
    if (stick) log.scrollTop = log.scrollHeight;
    return el;
  }

  function div(cls, html) {
    const el = document.createElement("div");
    el.className = cls;
    if (html !== undefined) el.innerHTML = html;
    return el;
  }

  function chunk(kind, text) {
    if (!current || current.kind !== kind) {
      if (kind === "thought") {
        const el = document.createElement("details");
        el.className = "thought";
        el.innerHTML = "<summary>Thinking</summary><div class='body'></div>";
        current = { kind, el, body: el.querySelector(".body"), text: "" };
      } else {
        const el = div(kind === "user" ? "msg user" : "msg agent");
        current = { kind, el, body: el, text: "" };
      }
      add(current.el);
    }
    current.text += text;
    const stick = atBottom();
    current.body.innerHTML = markdown(current.text);
    if (stick) log.scrollTop = log.scrollHeight;
  }

  function userMessage(text, labels) {
    current = null;
    const el = div("msg user", markdown(text || ""));
    if (labels && labels.length) {
      const chips = div("chips");
      for (const label of labels) {
        const chip = document.createElement("span");
        chip.className = "chip";
        chip.textContent = label;
        chips.appendChild(chip);
      }
      el.appendChild(chips);
    }
    add(el);
  }

  const ICONS = { read: "📄", edit: "✏️", delete: "🗑️", search: "🔎", execute: "▶", fetch: "🌐", think: "💭", other: "🔧" };

  function tool(m) {
    current = null;
    let t = tools.get(m.id);
    if (!t) {
      // The changes sit outside the folded part, so they show without opening it.
      const el = div("tool");
      el.innerHTML = "<details><summary><span class='icon'></span><span class='title'></span><span class='state'></span></summary><div class='body'></div></details><div class='changes'></div>";
      t = { el, kind: "other" };
      tools.set(m.id, t);
      add(el);
    }
    if (m.kind) t.kind = m.kind;
    if (m.title) t.el.querySelector(".title").textContent = m.title;
    t.el.querySelector(".icon").textContent = ICONS[t.kind] || ICONS.other;
    if (m.status) {
      t.el.dataset.status = m.status;
      t.el.querySelector(".state").textContent = { pending: "…", in_progress: "…", completed: "✓", failed: "✗" }[m.status] || "";
    }
    if (m.locations && m.locations.length) {
      const loc = m.locations[0];
      const title = t.el.querySelector(".title");
      title.classList.add("file");
      title.onclick = (e) => {
        e.preventDefault();
        vscode.postMessage({ type: "openFile", path: loc.path, line: loc.line });
      };
    }
    if (m.changes && m.changes.length) {
      const box = t.el.querySelector(".changes");
      box.innerHTML = "";
      for (const c of m.changes) {
        const b = document.createElement("button");
        b.className = "change";
        b.innerHTML = `${escapeHtml(c.path)} <span class="added">+${c.added}</span> <span class="removed">−${c.removed}</span> · ${c.created ? "new file" : "view changes"}`;
        b.onclick = () => vscode.postMessage({ type: "openDiff", key: c.key });
        box.appendChild(b);
      }
    }
    if (m.text !== undefined) t.el.querySelector(".body").innerHTML = m.text ? markdown(m.text) : "";
  }

  function permission(m) {
    current = null;
    const el = div("permission");
    const question = div("question", markdown(m.text || m.title || "Quark asks for permission"));
    el.appendChild(question);
    const row = div("buttons");
    for (const o of m.options) {
      const b = document.createElement("button");
      b.textContent = o.name;
      if (o.kind && o.kind.startsWith("reject")) b.className = "secondary";
      b.onclick = () => vscode.postMessage({ type: "permission", key: m.key, optionId: o.id });
      row.appendChild(b);
    }
    el.appendChild(row);
    permissions.set(m.key, { el, options: m.options });
    add(el);
    el.querySelector("button").focus();
  }

  function permissionDone(m) {
    const p = permissions.get(m.key);
    if (!p) return;
    permissions.delete(m.key);
    const option = p.options.find((o) => o.id === m.optionId);
    p.el.classList.add("answered");
    p.el.querySelector(".buttons").innerHTML = "";
    const answer = div("answer");
    answer.textContent = option ? `→ ${option.name}` : "→ Cancelled";
    p.el.appendChild(answer);
  }

  function notice(text, cls, buttons) {
    current = null;
    const el = div(`notice ${cls || ""}`, markdown(text));
    if (buttons && buttons.length) {
      const row = div("buttons");
      for (const [label, type] of buttons) {
        const b = document.createElement("button");
        b.textContent = label;
        b.onclick = () => vscode.postMessage({ type });
        row.appendChild(b);
      }
      el.appendChild(row);
    }
    add(el);
  }

  function setBusy(value) {
    busy = value;
    stop.hidden = !busy;
    send.disabled = busy;
    status.textContent = busy ? "Working…" : "";
    if (!busy) current = null;
  }

  function fillSelect(select, option) {
    if (!option) {
      select.hidden = true;
      return;
    }
    select.hidden = false;
    select.innerHTML = "";
    for (const o of option.options || []) {
      const el = document.createElement("option");
      el.value = o.value;
      el.textContent = o.name || o.value || "default model";
      if (o.description) el.title = o.description;
      select.appendChild(el);
    }
    select.value = option.currentValue;
  }

  function clearBar() {
    fillSelect(modeSelect, null);
    fillSelect(modelSelect, null);
    usage.textContent = "";
  }

  // -- events ---------------------------------------------------------------------------------

  window.addEventListener("message", (event) => {
    const m = event.data;
    switch (m.type) {
      case "reset":
        clearBar();
        log.innerHTML = "";
        tools.clear();
        permissions.clear();
        current = null;
        setBusy(false);
        break;
      case "user":
        userMessage(m.text, m.attachments);
        break;
      case "chunk":
        chunk(m.kind, m.text);
        break;
      case "tool":
        tool(m);
        break;
      case "permission":
        permission(m);
        break;
      case "permissionDone":
        permissionDone(m);
        break;
      case "busy":
        setBusy(m.busy);
        break;
      case "end":
        notice(
          {
            cancelled: "Stopped.",
            max_tokens: "The reply hit the token limit.",
            max_turn_requests: "Stopped after the maximum number of tool steps.",
            refusal: "The model refused.",
          }[m.reason] || `Stopped (${m.reason}).`,
          "muted",
        );
        break;
      case "config":
        fillSelect(modeSelect, (m.options || []).find((o) => o.id === "mode"));
        fillSelect(modelSelect, (m.options || []).find((o) => o.id === "model"));
        break;
      case "mode":
        modeSelect.value = m.value;
        break;
      case "usage":
        usage.textContent = m.size ? `${Math.round((100 * m.used) / m.size)}%` : "";
        usage.title = m.size ? `Context: ${m.used.toLocaleString()} of ${m.size.toLocaleString()} tokens` : "";
        break;
      case "commands":
        commands = m.commands;
        input.title = commands.length ? "Commands: " + commands.map((c) => "/" + c.name).join(", ") : "";
        break;
      case "attachments":
        attachments.innerHTML = "";
        m.labels.forEach((label, index) => {
          const chip = document.createElement("span");
          chip.className = "chip";
          chip.textContent = label + " ";
          const x = document.createElement("button");
          x.className = "x";
          x.textContent = "×";
          x.title = "Remove";
          x.onclick = () => vscode.postMessage({ type: "removeAttachment", index });
          chip.appendChild(x);
          attachments.appendChild(chip);
        });
        break;
      case "focus":
        input.focus();
        break;
      case "notice":
        notice(m.text, "", m.restart ? [["Restart", "restart"]] : []);
        break;
      case "error":
        setBusy(false);
        notice(m.text, "error", m.setup ? [["Set up Quark", "setup"], ["Restart", "restart"]] : [["Show log", "showLog"]]);
        break;
      case "stopped":
        setBusy(false);
        clearBar();
        notice(m.text, "error", [["Restart", "restart"], ["Show log", "showLog"]]);
        break;
    }
  });

  function submit() {
    if (busy) return;
    const text = input.value;
    if (!text.trim() && !attachments.children.length) return;
    input.value = "";
    vscode.postMessage({ type: "send", text });
  }

  send.onclick = submit;
  stop.onclick = () => vscode.postMessage({ type: "stop" });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      submit();
    }
  });
  modeSelect.onchange = () => vscode.postMessage({ type: "config", id: "mode", value: modeSelect.value });
  modelSelect.onchange = () => vscode.postMessage({ type: "config", id: "model", value: modelSelect.value });

  vscode.postMessage({ type: "ready" });
})();
