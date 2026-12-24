"""SQLite browser: look inside the project's SQLite databases, safely.

Gives the model a `query_sqlite` tool that opens a database read-only: with no query it describes
the tables (columns, row counts), with one it runs it and returns a small table. It can't change
the file, attach another one or load extensions, and a query stops after 10 seconds. No approval
needed, since nothing can be written (unlike running the sqlite3 program with run_shell).

In quark web and the desktop app, a "Database" panel lists the project's *.db / *.sqlite files,
their tables, and runs your own read-only queries, with "Ask Quark" to explain a table.

    quark plugin install sqlite-browser
    quark --plugins-mode auto web          # or "plugins_mode": "auto" in ~/.quark/config.json

Only files inside the project are opened. No network.
"""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from quark.plugins import Panel, Plugin
from quark.tools.base import Tool

MAX_ROWS = 200
MAX_CELL = 300
MAX_SECONDS = 10
EXTENSIONS = (".db", ".sqlite", ".sqlite3", ".db3")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target"}
SQLITE_MAGIC = b"SQLite format 3\x00"
DENY = {sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH}


def inside(root: Path, path: str) -> Path:
    target = (root / path).resolve()
    root = root.resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"{path} is outside the project")
    if not target.is_file():
        raise ValueError(f"{path} isn't a file")
    with open(target, "rb") as handle:
        if handle.read(16) != SQLITE_MAGIC:
            raise ValueError(f"{path} isn't an SQLite database")
    return target


def connect(target: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{target.as_uri()}?mode=ro", uri=True, timeout=2, check_same_thread=False)
    connection.execute("PRAGMA query_only = ON")
    connection.set_authorizer(lambda action, *rest: sqlite3.SQLITE_DENY if action in DENY else sqlite3.SQLITE_OK)
    deadline = time.monotonic() + MAX_SECONDS
    connection.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
    return connection


def _cell(value) -> object:
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    if isinstance(value, str) and len(value) > MAX_CELL:
        return value[:MAX_CELL] + "…"
    return value


def describe(target: Path) -> dict:
    with closing(connect(target)) as db:
        tables = []
        for name, kind in db.execute(
            "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ):
            quoted = '"' + name.replace('"', '""') + '"'
            columns = [{"name": c[1], "type": c[2], "pk": bool(c[5])} for c in db.execute(f"PRAGMA table_info({quoted})")]
            try:
                rows = db.execute(f"SELECT count(*) FROM {quoted}").fetchone()[0]
            except sqlite3.Error:
                rows = None
            tables.append({"name": name, "kind": kind, "columns": columns, "rows": rows})
    return {"tables": tables}


def query(target: Path, sql: str, limit: int = MAX_ROWS) -> dict:
    limit = max(1, min(int(limit or MAX_ROWS), MAX_ROWS))
    with closing(connect(target)) as db:
        try:
            cursor = db.execute(sql)
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc):
                raise ValueError(f"the query took more than {MAX_SECONDS}s and was stopped") from exc
            raise
        columns = [c[0] for c in cursor.description or []]
        rows = [[_cell(v) for v in row] for row in cursor.fetchmany(limit + 1)]
    more = len(rows) > limit
    return {"columns": columns, "rows": rows[:limit], "more": more}


def databases(root: Path) -> list[str]:
    found = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for name in names:
            if name.lower().endswith(EXTENSIONS):
                path = Path(folder) / name
                try:
                    with open(path, "rb") as handle:
                        if handle.read(16) == SQLITE_MAGIC:
                            found.append(path.relative_to(root).as_posix())
                except OSError:
                    continue
        if len(found) >= 50:
            break
    return sorted(found)


def as_table(result: dict) -> str:
    if not result["columns"]:
        return "The statement ran and returned no rows."
    lines = [" | ".join(result["columns"])]
    lines += [" | ".join("NULL" if v is None else str(v) for v in row) for row in result["rows"]]
    if result["more"]:
        lines.append(f"[only the first {len(result['rows'])} rows; add LIMIT/OFFSET or WHERE to see others]")
    elif not result["rows"]:
        lines.append("(no rows)")
    return "\n".join(lines)


def make_panel(*args, text=None, **kwargs) -> Panel:
    """A Panel with a terminal version (`/panel` in quark tui) where this Quark has them."""
    try:
        return Panel(*args, text=text, **kwargs)
    except TypeError:  # Quark before terminal panels
        return Panel(*args, **kwargs)


class QuerySqlite(Tool):
    name = "query_sqlite"
    description = (
        "Read an SQLite database in the project, read-only. Without `sql`: list its tables with columns "
        "and row counts. With `sql`: run that query (SELECT, WITH, PRAGMA…) and get up to 200 rows. Can't "
        "change anything. Without `path`: list the project's database files."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Database file, relative to the project."},
            "sql": {"type": "string", "description": "Optional query."},
            "limit": {"type": "integer", "description": f"Rows to return (at most {MAX_ROWS})."},
        },
    }

    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, path: str | None = None, sql: str | None = None, limit: int | None = None) -> str:
        try:
            if not path:
                found = databases(self.workspace)
                return "Databases in the project:\n" + "\n".join(found) if found else "No SQLite databases found in the project."
            target = inside(self.workspace, path)
            if not sql:
                lines = []
                for t in describe(target)["tables"]:
                    cols = ", ".join(f"{c['name']} {c['type']}".strip() + (" PK" if c["pk"] else "") for c in t["columns"])
                    lines.append(f"{t['kind']} {t['name']} ({t['rows']} rows): {cols}")
                return "\n".join(lines) or "The database has no tables."
            return as_table(query(target, sql, limit or MAX_ROWS))
        except (ValueError, sqlite3.Error, sqlite3.Warning, OSError) as exc:  # Warning: two statements on Python 3.10
            return f"Error: {exc}"


PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<style>
  body { padding: 12px 14px 24px; }
  select, textarea { width: 100%; box-sizing: border-box; padding: 8px 10px; border-radius: var(--radius);
                     border: 1px solid var(--border); background: var(--surface); color: var(--text); font: 13px var(--mono); }
  textarea { min-height: 70px; resize: vertical; margin-top: 8px; }
  .row { display: flex; gap: 8px; margin: 8px 0; align-items: center; flex-wrap: wrap; }
  button { border: 1px solid var(--border); background: var(--surface); color: var(--text); border-radius: 999px;
           padding: 5px 12px; font: 13px var(--font); cursor: pointer; }
  button.main { background: var(--accent); border-color: var(--accent); color: var(--accent-text, #fff); font-weight: 600; }
  .tables { display: flex; flex-wrap: wrap; gap: 6px; margin: 6px 0 4px; }
  .chip { font: 12px var(--mono); border-radius: 999px; }
  .chip small { color: var(--faint); }
  .meta { color: var(--faint); font-size: 12px; overflow-wrap: anywhere; }
  .cols { color: var(--muted); font: 11.5px var(--mono); margin: 4px 0; overflow-wrap: anywhere; }
  .grid { overflow: auto; max-height: 60vh; border: 1px solid var(--border); border-radius: 8px; margin-top: 8px; }
  table { border-collapse: collapse; font: 12px var(--mono); min-width: 100%; }
  th, td { padding: 4px 8px; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; max-width: 320px;
           overflow: hidden; text-overflow: ellipsis; }
  th { position: sticky; top: 0; background: var(--surface-2); }
  td.null { color: var(--faint); font-style: italic; }
  .err { color: var(--danger); white-space: pre-wrap; font: 12px var(--mono); }
  .empty { color: var(--muted); text-align: center; margin-top: 40px; }
</style></head>
<body>
  <select id="db" aria-label="Database"></select>
  <div class="tables" id="tables"></div>
  <div class="cols" id="cols"></div>
  <textarea id="sql" placeholder="SELECT * FROM … LIMIT 50" aria-label="Query"></textarea>
  <div class="row"><button class="main" id="go">Run</button><button id="ask" hidden>Ask Quark about this table</button><span class="meta" id="meta"></span></div>
  <div id="out"></div>
<script>
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  let tables = [], current = null;
  const q = (n) => '"' + n.replaceAll('"', '""') + '"';
  async function loadDbs() {
    const r = await quark.call("databases");
    $("db").replaceChildren(...r.databases.map((d) => { const o = el("option", null, d); o.value = d; return o; }));
    if (!r.databases.length) { document.body.replaceChildren(el("p", "empty", "No SQLite databases (*.db, *.sqlite) in this project.")); return; }
    await loadTables();
  }
  async function loadTables() {
    $("out").replaceChildren(); $("cols").textContent = ""; $("ask").hidden = true; current = null;
    try {
      tables = (await quark.call("describe", { path: $("db").value })).tables;
      $("tables").replaceChildren(...tables.map((t) => {
        const b = el("button", "chip", t.name + " "); b.append(el("small", null, t.rows == null ? "" : String(t.rows)));
        b.onclick = () => pick(t); return b;
      }));
      $("meta").textContent = `${tables.length} tables`;
    } catch (e) { $("out").replaceChildren(el("div", "err", e.message)); }
  }
  function pick(t) {
    current = t; $("ask").hidden = false;
    $("cols").textContent = t.columns.map((c) => c.name + (c.type ? " " + c.type : "") + (c.pk ? " PK" : "")).join(" · ");
    $("sql").value = `SELECT * FROM ${q(t.name)} LIMIT 50`; run();
  }
  async function run() {
    const out = $("out"); out.replaceChildren(); $("meta").textContent = "Running…";
    try {
      const r = await quark.call("query", { path: $("db").value, sql: $("sql").value });
      if (r.error) { $("meta").textContent = ""; out.append(el("div", "err", r.error)); return; }
      $("meta").textContent = `${r.rows.length}${r.more ? "+" : ""} rows`;
      if (!r.columns.length) return;
      const table = el("table"), head = el("tr");
      head.append(...r.columns.map((c) => el("th", null, c)));
      table.append(head);
      for (const row of r.rows) {
        const tr = el("tr");
        tr.append(...row.map((v) => v === null ? el("td", "null", "NULL") : el("td", null, String(v))));
        table.append(tr);
      }
      const grid = el("div", "grid"); grid.append(table); out.append(grid);
    } catch (e) { $("meta").textContent = ""; out.append(el("div", "err", e.message)); }
  }
  $("db").onchange = loadTables;
  $("go").onclick = run;
  $("sql").onkeydown = (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) run(); };
  $("ask").onclick = () => current && quark.suggest(`Explain the table ${current.name} in ${$("db").value}: what it stores, how it relates to the other tables, and where the code uses it. Use query_sqlite to look at it (read-only).`);
  loadDbs();
</script>
</body></html>"""


class SqliteBrowser(Plugin):
    name = "sqlite-browser"

    def tools(self, workspace: Path) -> list[Tool]:
        return [QuerySqlite(Path(workspace))]

    def panels(self, workspace: Path) -> list[Panel]:
        root = Path(workspace)

        def describe_action(args):
            return describe(inside(root, str(args.get("path") or "")))

        def query_action(args):
            try:
                return query(inside(root, str(args.get("path") or "")), str(args.get("sql") or ""))
            except (ValueError, sqlite3.Error, sqlite3.Warning) as exc:
                return {"error": str(exc)}

        def text() -> str:
            found = databases(root)
            if not found:
                return "No SQLite databases in this project."
            lines = []
            for path in found[:10]:
                lines.append(f"**{path}**")
                try:
                    lines += [f"- {t['name']} ({t['rows']} rows)" for t in describe(inside(root, path))["tables"]]
                except (ValueError, sqlite3.Error, sqlite3.Warning) as exc:
                    lines.append(f"- {exc}")
            return "\n".join(lines)

        return [make_panel("database", "Database", PAGE, text=text, actions={
            "databases": lambda args: {"databases": databases(root)},
            "describe": describe_action,
            "query": query_action,
        })]


PLUGIN = SqliteBrowser()
