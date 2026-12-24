"""TODO board: a Quark plugin with a panel of its own.

Lists the TODO, FIXME, HACK, XXX and BUG notes in the project's code, beside the conversation
in quark web and the desktop app, and gives the model a `find_todos` tool with the same list.
Each note has an "Ask Quark" button that writes a request about it in the message box (you
still send it yourself). The board refreshes as soon as Quark changes a file or runs a command
(it may have just fixed a note), and again after every answer. In the terminal, `/panel todos`
shows the same list beside the conversation.

Install it and turn plugins on (quark web and the desktop app can't ask, so `auto`):

    quark plugin install examples/plugins/todo_board.py      # into ~/.quark/plugins/
    quark --plugins-mode auto web                            # or "plugins_mode": "auto" in ~/.quark/config.json

It reads files and nothing else: no network, no writes, no commands.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
from pathlib import Path

from quark.plugins import Panel, Plugin
from quark.tools.base import Tool

TAGS = ("TODO", "FIXME", "HACK", "XXX", "BUG")
NOTE = re.compile(r"(?:#|//|/\*|<!--|--|;|\*)\s*(TODO|FIXME|HACK|XXX|BUG)\b[\s:(\-]*(.*)")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target", ".mypy_cache", ".pytest_cache"}
MAX_FILES = 5000
MAX_BYTES = 512 * 1024
MAX_NOTES = 1000


def project_files(root: Path) -> list[Path]:
    """The files git tracks (so .gitignore is respected), or a walk without the usual clutter."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root, capture_output=True, timeout=20, check=True,
        ).stdout
        files = [root / name for name in out.decode("utf-8", "replace").split("\0") if name]
    except (OSError, subprocess.SubprocessError):
        files = []
        for folder, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
            files += [Path(folder) / n for n in names]
            if len(files) > MAX_FILES:
                break
    return files[:MAX_FILES]


def inside_quotes(line: str, position: int) -> bool:
    """Whether `position` falls inside a '...', "..." or `...` on this line: a note written in a
    string (a test's sample code, say) isn't a note."""
    quote = None
    i = 0
    while i < position:
        char = line[i]
        if char == "\\":
            i += 2
            continue
        if quote is None and char in "'\"`":
            quote = char
        elif char == quote:
            quote = None
        i += 1
    return quote is not None


def find_notes(root: Path) -> dict:
    root = root.resolve()
    notes, scanned = [], 0
    for path in project_files(root):
        try:
            real = path.resolve()
            if root not in real.parents or not real.is_file() or real.stat().st_size > MAX_BYTES:
                continue
            text = real.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue  # not text, or gone
        scanned += 1
        for number, line in enumerate(text.splitlines(), 1):
            match = NOTE.search(line)
            if match and not inside_quotes(line, match.start()):
                notes.append({
                    "file": real.relative_to(root).as_posix(),
                    "line": number,
                    "tag": match.group(1),
                    "text": match.group(2).strip().rstrip("*/->").strip()[:300],
                })
                if len(notes) >= MAX_NOTES:
                    return {"notes": notes, "files": scanned, "truncated": True}
    return {"notes": notes, "files": scanned, "truncated": False}


class FindTodos(Tool):
    name = "find_todos"
    description = "List the TODO/FIXME/HACK/XXX/BUG notes left in the project's code, with file and line."
    parameters = {
        "type": "object",
        "properties": {"tag": {"type": "string", "enum": list(TAGS), "description": "Only this kind."}},
    }

    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, tag: str | None = None) -> str:
        found = find_notes(self.workspace)
        notes = [n for n in found["notes"] if not tag or n["tag"] == tag]
        if not notes:
            return "No notes found."
        lines = [f"{n['file']}:{n['line']}  {n['tag']}  {n['text']}" for n in notes[:200]]
        if len(notes) > 200:
            lines.append(f"... and {len(notes) - 200} more")
        return "\n".join(lines)


PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<style>
  body { padding: 12px 14px 24px; }
  .bar { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; margin-bottom: 10px; }
  input { flex: 1 1 100%; padding: 8px 10px; border-radius: var(--radius); border: 1px solid var(--border);
          background: var(--surface); color: var(--text); font: inherit; }
  .chip { border: 1px solid var(--border); background: var(--surface); color: var(--text-2); border-radius: 999px;
          padding: 3px 10px; font: 12px var(--font); cursor: pointer; }
  .chip[aria-pressed="true"] { background: var(--accent-soft); color: var(--text); border-color: var(--accent); }
  .meta { color: var(--faint); font-size: 12px; margin: 4px 0 12px; }
  h3 { font: 600 12px var(--mono); color: var(--text-2); margin: 16px 0 6px; word-break: break-all; }
  .note { display: grid; grid-template-columns: 48px 1fr auto; gap: 8px; align-items: start; padding: 7px 8px;
          border-radius: 8px; }
  .note:hover { background: var(--surface-2); }
  .tag { justify-self: start; font: 600 10px var(--mono); padding: 2px 6px; border-radius: 5px; background: var(--surface-2); color: var(--muted); }
  .tag.FIXME, .tag.BUG { color: var(--danger); }
  .tag.HACK, .tag.XXX { color: var(--warn); }
  .text { min-width: 0; overflow-wrap: anywhere; }
  .line { color: var(--faint); font: 11px var(--mono); }
  button.ask { border: 0; background: none; color: var(--accent); cursor: pointer; font: 12px var(--font); white-space: nowrap; }
  .empty { color: var(--muted); text-align: center; margin-top: 40px; }
</style></head>
<body>
  <div class="bar"><input id="q" placeholder="Filter by text or file" aria-label="Filter"></div>
  <div class="bar" id="chips"></div>
  <div class="meta" id="meta">Looking…</div>
  <div id="list"></div>
<script>
  const TAGS = ["TODO", "FIXME", "HACK", "XXX", "BUG"];
  let data = { notes: [] }, only = null;
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

  function render() {
    const q = $("q").value.trim().toLowerCase();
    const shown = data.notes.filter((n) => (!only || n.tag === only) &&
      (!q || n.text.toLowerCase().includes(q) || n.file.toLowerCase().includes(q)));
    $("chips").replaceChildren(...TAGS.map((t) => {
      const count = data.notes.filter((n) => n.tag === t).length;
      const b = el("button", "chip", `${t} ${count}`);
      b.setAttribute("aria-pressed", String(only === t));
      b.onclick = () => { only = only === t ? null : t; render(); };
      return b;
    }));
    $("meta").textContent = `${shown.length} of ${data.notes.length} notes in ${data.files} files` + (data.truncated ? " (only the first 1000)" : "");
    const list = $("list");
    list.replaceChildren();
    if (!shown.length) { list.append(el("p", "empty", data.notes.length ? "Nothing matches." : "No notes left. Nice.")); return; }
    let file = null;
    for (const n of shown) {
      if (n.file !== file) { file = n.file; list.append(el("h3", null, file)); }
      const row = el("div", "note");
      const body = el("div", "text");
      body.append(el("div", null, n.text || "(no text)"), el("div", "line", `line ${n.line}`));
      const ask = el("button", "ask", "Ask Quark");
      ask.onclick = () => quark.suggest(`Take care of the ${n.tag} at ${n.file}:${n.line} ("${n.text}"). Fix it if you can, and remove the note when it's done.`);
      row.append(el("span", `tag ${n.tag}`, n.tag), body, ask);
      list.append(row);
    }
  }

  async function load() {
    try { data = await quark.call("scan"); render(); }
    catch (err) { $("meta").textContent = err.message; }
  }
  $("q").oninput = render;
  quark.on("turn_end", load);
  quark.on("push", (found) => { data = found; render(); });  // Quark just changed a file
  load();
</script>
</body></html>"""


CHANGES_FILES = {"write_file", "edit_file", "delete_file", "delete_directory", "run_shell"}


def as_markdown(found: dict) -> str:
    """The terminal's version of the board (`/panel todos` in quark tui)."""
    notes = found["notes"]
    if not notes:
        return "No notes left. Nice."
    counts = ", ".join(f"{tag} {sum(n['tag'] == tag for n in notes)}" for tag in TAGS)
    lines = [f"{len(notes)} notes in {found['files']} files: {counts}", ""]
    file = None
    for n in notes[:300]:
        if n["file"] != file:
            file = n["file"]
            lines += ["", f"**{file}**", ""]
        text = n["text"].replace("`", "'") or "(no text)"
        lines.append(f"- `{n['tag']}` line {n['line']}: {text}")
    if len(notes) > 300:
        lines.append(f"\n... and {len(notes) - 300} more")
    return "\n".join(lines)


class TodoBoard(Plugin):
    name = "todo-board"

    def __init__(self):
        self.workspace: Path | None = None
        self.panel: Panel | None = None
        self._scanning = threading.Lock()

    def tools(self, workspace: Path) -> list[Tool]:
        return [FindTodos(workspace)]

    def panels(self, workspace: Path) -> list[Panel]:
        self.workspace = workspace
        self.panel = Panel(
            "todos",
            "TODO board",
            PAGE,
            actions={"scan": lambda args: find_notes(workspace)},
            text=lambda: as_markdown(find_notes(workspace)),
        )
        return [self.panel]

    def on_tool_result(self, name: str, arguments: dict, output: str) -> None:
        # Quark changed a file (or ran a command that may have): show the board as it is now,
        # without waiting for the end of the answer.
        # Scanned on a thread of its own, so the answer doesn't wait for it; one at a time.
        if name not in CHANGES_FILES or self.panel is None or self.workspace is None or self._scanning.locked():
            return

        def scan(panel=self.panel, workspace=self.workspace):
            with self._scanning:
                panel.push(find_notes(workspace))

        threading.Thread(target=scan, name="todo-board-scan", daemon=True).start()


PLUGIN = TodoBoard()
