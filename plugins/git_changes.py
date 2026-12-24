"""Git changes: what changed in the project, at a glance, and a review in one tap.

A "Changes" panel in quark web and the desktop app lists the files changed since the last commit
(with lines added and removed), shows each file's diff when you tap it, and has two buttons that
write a request in the message box: "Review these changes" and "Write a commit message". Handy on
the phone, to see what Quark just did before you say anything.

It also gives the model a `git_changes` tool: branch, commits ahead/behind, the changed files and,
for one file, its diff. Read-only, so it never needs approval (unlike running git with run_shell).

    quark plugin install git-changes
    quark --plugins-mode auto web          # or "plugins_mode": "auto" in ~/.quark/config.json

It only reads: no commits, no network, nothing written. External diff and textconv drivers and
fsmonitor are turned off. Git still applies the repository's own clean filters, as it does
when you run `git status` yourself.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from quark.plugins import Panel, Plugin
from quark.tools.base import Tool

MAX_DIFF = 60_000
MAX_FILES = 400
SAFE = ["-c", "core.fsmonitor=false", "-c", "core.pager=cat", "-c", "diff.external=", "-c", "color.ui=false"]
STATUS = {"M": "modified", "A": "added", "D": "deleted", "R": "renamed", "C": "copied", "T": "type changed",
          "U": "conflict", "?": "new"}


def git(root: Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(
        ["git", *SAFE, "--no-pager", *args], cwd=root, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=30, stdin=subprocess.DEVNULL,
    )
    if check and done.returncode != 0:
        raise RuntimeError(done.stderr.strip() or f"git {args[0]} failed")
    return done.stdout


def changes(root: Path) -> dict:
    try:
        top = git(root, "rev-parse", "--show-toplevel").strip()
    except (RuntimeError, OSError) as exc:
        return {"error": f"Not a git repository ({exc})." if "not a git" in str(exc).lower() else str(exc)}
    top_path = Path(top)
    branch = git(root, "branch", "--show-current", check=False).strip() or "(detached)"
    has_head = git(root, "rev-parse", "--verify", "-q", "HEAD", check=False).strip() != ""
    ahead = behind = None
    if has_head:
        counts = git(root, "rev-list", "--left-right", "--count", "HEAD...@{upstream}", check=False).split()
        if len(counts) == 2:
            ahead, behind = int(counts[0]), int(counts[1])
    numstat: dict[str, tuple[str, str]] = {}
    if has_head:
        for line in git(root, "diff", "HEAD", "--numstat", "--no-ext-diff", "--no-textconv", "-z", check=False).split("\0"):
            parts = line.split("\t")
            if len(parts) == 3 and parts[2]:
                numstat[parts[2]] = (parts[0], parts[1])
    files = []
    raw = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all").split("\0")
    i = 0
    while i < len(raw):
        entry = raw[i]
        i += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        if code[0] in "RC":
            i += 1  # the old name follows
        letter = "?" if code == "??" else ("U" if "U" in code else (code[0] if code[0] != " " else code[1]))
        added, removed = numstat.get(path, ("", ""))
        if code == "??":
            try:
                target = top_path / path
                added = str(target.read_text(encoding="utf-8").count("\n")) if target.stat().st_size < 2_000_000 else "-"
            except (OSError, UnicodeDecodeError):
                added = "-"
        files.append({
            "path": path, "status": STATUS.get(letter, letter), "staged": code[0] not in " ?",
            "added": added, "removed": removed,
        })
        if len(files) >= MAX_FILES:
            break
    last = git(root, "log", "-1", "--format=%h %s", check=False).strip() if has_head else ""
    return {"branch": branch, "ahead": ahead, "behind": behind, "files": files, "last_commit": last,
            "root": top_path.name, "truncated": len(files) >= MAX_FILES}


def diff(root: Path, path: str) -> dict:
    top = Path(git(root, "rev-parse", "--show-toplevel").strip()).resolve()
    target = (top / path).resolve()
    if top != target and top not in target.parents:
        return {"error": "That path is outside the repository."}
    rel = target.relative_to(top).as_posix()
    tracked = git(top, "ls-files", "--error-unmatch", "--", rel, check=False).strip() != ""
    if tracked:
        has_head = git(top, "rev-parse", "--verify", "-q", "HEAD", check=False).strip() != ""
        text = git(top, "diff", *(["HEAD"] if has_head else ["--cached"]), "--no-ext-diff", "--no-textconv", "--", rel, check=False)
    else:
        try:
            body = target.read_text(encoding="utf-8")
            text = f"new file {rel}\n" + "".join(f"+{line}\n" for line in body.splitlines())
        except (OSError, UnicodeDecodeError):
            text = f"new file {rel} (not text)"
    cut = len(text) > MAX_DIFF
    return {"path": rel, "diff": text[:MAX_DIFF], "cut": cut}


def as_text(found: dict) -> str:
    if found.get("error"):
        return found["error"]
    head = f"Branch {found['branch']}"
    if found["ahead"] is not None:
        head += f", {found['ahead']} ahead / {found['behind']} behind its upstream"
    if found["last_commit"]:
        head += f". Last commit: {found['last_commit']}"
    if not found["files"]:
        return head + "\nNo changes since the last commit."
    lines = [head, f"{len(found['files'])} changed files:"]
    for f in found["files"]:
        stats = f" +{f['added']} -{f['removed']}" if f["added"] or f["removed"] else ""
        lines.append(f"  {f['status']:<9} {f['path']}{stats}{' (staged)' if f['staged'] else ''}")
    return "\n".join(lines)


def make_panel(*args, text=None, **kwargs) -> Panel:
    """A Panel with a terminal version (`/panel` in quark tui) where this Quark has them."""
    try:
        return Panel(*args, text=text, **kwargs)
    except TypeError:  # Quark before terminal panels
        return Panel(*args, **kwargs)


class GitChanges(Tool):
    name = "git_changes"
    description = (
        "Read-only git overview of the project: branch, commits ahead/behind, and the files changed "
        "since the last commit with lines added/removed. Pass `path` to get that file's diff. No approval needed."
    )
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "Optional: a file to show the diff of."}},
    }

    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, path: str | None = None) -> str:
        try:
            if path:
                found = diff(self.workspace, path)
                if found.get("error"):
                    return found["error"]
                text = found["diff"] or f"No changes in {found['path']}."
                return text + ("\n[diff cut]" if found["cut"] else "")
            return as_text(changes(self.workspace))
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            return f"Error: {exc}"


PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<style>
  body { padding: 12px 14px 24px; }
  .head { font-weight: 600; font-size: 15px; overflow-wrap: anywhere; }
  .meta { color: var(--faint); font-size: 12px; margin: 2px 0 10px; overflow-wrap: anywhere; }
  .acts { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 10px; }
  .acts button { border: 1px solid var(--border); background: var(--surface); color: var(--text); border-radius: 999px;
                 padding: 5px 12px; font: 13px var(--font); cursor: pointer; }
  .file { display: grid; grid-template-columns: 70px 1fr auto; gap: 8px; align-items: center; padding: 7px 8px;
          border-radius: 8px; cursor: pointer; border: 0; background: none; color: inherit; width: 100%; text-align: left; font: inherit; }
  .file:hover, .file[aria-expanded="true"] { background: var(--surface-2); }
  .st { font: 600 10px var(--mono); color: var(--muted); text-transform: uppercase; }
  .st.new, .st.added { color: var(--ok); } .st.deleted, .st.conflict { color: var(--danger); }
  .path { font: 12px var(--mono); overflow-wrap: anywhere; }
  .num { font: 11px var(--mono); white-space: nowrap; }
  .plus { color: var(--ok); } .minus { color: var(--danger); }
  pre { white-space: pre-wrap; overflow-wrap: anywhere; font: 11.5px/1.45 var(--mono); background: var(--code-bg);
        padding: 6px 8px; border-radius: 6px; margin: 2px 0 10px; max-height: 360px; overflow: auto; }
  pre span.a { color: var(--ok); } pre span.d { color: var(--danger); } pre span.h { color: var(--muted); }
  .empty { color: var(--muted); text-align: center; margin-top: 40px; }
</style></head>
<body>
  <div class="head" id="head">Changes</div>
  <div class="meta" id="meta">Looking…</div>
  <div class="acts" id="acts" hidden>
    <button id="review">Review these changes</button>
    <button id="commit">Write a commit message</button>
  </div>
  <div id="list"></div>
<script>
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  let open = null;
  function colour(text) {
    const pre = el("pre");
    for (const line of text.split("\n")) {
      const cls = line.startsWith("+") && !line.startsWith("+++") ? "a" : line.startsWith("-") && !line.startsWith("---") ? "d"
        : line.startsWith("@@") || line.startsWith("diff ") || line.startsWith("index ") ? "h" : null;
      pre.append(el("span", cls, line + "\n"));
    }
    return pre;
  }
  async function toggle(f, row) {
    const next = row.nextElementSibling;
    if (next && next.tagName === "PRE") { next.remove(); row.setAttribute("aria-expanded", "false"); open = null; return; }
    row.setAttribute("aria-expanded", "true"); open = f.path;
    try {
      const d = await quark.call("diff", { path: f.path });
      row.after(d.error ? el("pre", null, d.error) : colour((d.diff || "No changes.") + (d.cut ? "\n[cut]" : "")));
    } catch (e) { row.after(el("pre", null, e.message)); }
  }
  function show(s) {
    const list = $("list"); list.replaceChildren();
    if (s.error) { $("head").textContent = "Changes"; $("meta").textContent = s.error; $("acts").hidden = true; return; }
    $("head").textContent = `${s.root} · ${s.branch}`;
    const sync = s.ahead == null ? "" : ` · ${s.ahead} ahead, ${s.behind} behind`;
    $("meta").textContent = (s.last_commit ? "Last commit: " + s.last_commit : "No commits yet") + sync;
    $("acts").hidden = !s.files.length;
    if (!s.files.length) { list.append(el("p", "empty", "Nothing changed since the last commit.")); return; }
    for (const f of s.files) {
      const row = el("button", "file"); row.setAttribute("aria-expanded", "false");
      const num = el("span", "num");
      if (f.added !== "") num.append(el("span", "plus", "+" + f.added + " "));
      if (f.removed !== "") num.append(el("span", "minus", "−" + f.removed));
      row.append(el("span", "st " + f.status, f.status), el("span", "path", f.path), num);
      row.onclick = () => toggle(f, row);
      list.append(row);
      if (f.path === open) toggle(f, row);
    }
  }
  async function refresh() { try { show(await quark.call("status")); } catch (e) { $("meta").textContent = e.message; } }
  $("review").onclick = () => quark.suggest("Review the uncommitted changes in this project (use git_changes and the diffs): bugs, missing tests, anything risky. Don't change anything yet; tell me what you find.");
  $("commit").onclick = () => quark.suggest("Write a commit message for the uncommitted changes (use git_changes to read them): a short subject line and a body saying why. Don't commit; just show it to me.");
  quark.on("turn_end", refresh);
  refresh();
</script>
</body></html>"""


class GitChangesPlugin(Plugin):
    name = "git-changes"

    def tools(self, workspace: Path) -> list[Tool]:
        return [GitChanges(workspace)]

    def panels(self, workspace: Path) -> list[Panel]:
        def status(args):
            try:
                return changes(workspace)
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                return {"error": str(exc)}

        def one(args):
            try:
                return diff(workspace, str(args.get("path") or ""))
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                return {"error": str(exc)}

        def text() -> str:
            return "```\n" + as_text(status({})) + "\n```"

        return [make_panel("changes", "Changes", PAGE, actions={"status": status, "diff": one}, text=text)]


PLUGIN = GitChangesPlugin()
