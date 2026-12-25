"""The plugins in plugins/ (the plugin index), each doing its job on a real project."""

import json
import shutil
import sqlite3
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from quark import config
from quark.plugins import load_plugin
from quark.tools.approval import approve_all

PLUGINS = Path(__file__).resolve().parent.parent / "plugins"
HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0


def plugin(name):
    loaded = load_plugin(PLUGINS / f"{name}.py")
    assert loaded is not None
    return loaded


def git(root, *args):
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
                   cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    if not HAS_GIT:
        pytest.skip("git isn't installed")
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (root / ".gitignore").write_text(".env\n")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first")
    return root


# -- test-runner ---------------------------------------------------------------------------


def test_runner_finds_the_test_command(tmp_path):
    tr = plugin("test_runner")
    detect = type(tr).__init__.__globals__["detect_command"]
    assert detect(tmp_path) is None
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": "vitest run"}}))
    (tmp_path / "pnpm-lock.yaml").write_text("")
    assert detect(tmp_path) == ("pnpm test", "node")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    command, kind = detect(tmp_path)
    assert kind == "pytest" and "-m pytest" in command
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents" / "test-command").write_text("make check\n")
    assert detect(tmp_path) == ("make check", "generic")


def make_python_project(root: Path):
    (root / "pytest.ini").write_text("[pytest]\n")
    (root / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (root / "test_calc.py").write_text(
        "from calc import add\n\n"
        "def test_add():\n    assert add(2, 2) == 4\n\n"
        "def test_zero():\n    assert add(0, 0) == 0\n\n"
        "def test_print():\n    print('lots of noise ' * 50)\n    assert True\n"
    )


def test_run_tests_returns_only_the_failures(tmp_path, monkeypatch):
    monkeypatch.setenv("QUARK_SHELL_MODE", "auto")
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "home")
    make_python_project(tmp_path)
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents" / "test-command").write_text(f"{Path(sys.executable).as_posix()} -m pytest -q --tb=short -rfE -p no:cacheprovider\n")
    tr = plugin("test_runner")
    [tool] = tr.tools(tmp_path)
    assert tool.confirm is approve_all  # shell_mode auto
    out = tool.run()
    assert out.startswith("FAILED:")
    assert "1 failed, 2 passed" in out
    assert "test_add" in out and "assert 0 == 4" in out
    assert "test_zero" not in out.split("✗", 1)[1]  # only the failing test is listed
    assert len(out) < 2000

    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    shutil.rmtree(tmp_path / "__pycache__", ignore_errors=True)  # same size, same second: Python would reuse it
    out = tool.run(only="test_calc.py::test_add")
    assert out.startswith("PASSED:") and "1 passed" in out


def test_run_tests_asks_first_and_respects_a_no(tmp_path, monkeypatch):
    monkeypatch.setenv("QUARK_SHELL_MODE", "ask")
    make_python_project(tmp_path)
    tr = plugin("test_runner")
    [tool] = tr.tools(tmp_path)
    asked = []
    tool.confirm = lambda detail: asked.append(detail) or False
    out = tool.run()
    assert "rejected" in out
    assert asked and "pytest" in asked[0]
    assert tool.approval_question == "Run shell command?"  # routed to the app's approval card


def test_run_tests_panel_shows_the_last_run(tmp_path, monkeypatch):
    monkeypatch.setenv("QUARK_SHELL_MODE", "ask")
    make_python_project(tmp_path)
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents" / "test-command").write_text(f"{Path(sys.executable).as_posix()} -m pytest -q --tb=short -p no:cacheprovider\n")
    tr = plugin("test_runner")
    [panel] = tr.panels(tmp_path)
    pushed = []
    panel._listeners.append(pushed.append)
    assert panel.actions["state"]({})["last"] is None
    state = panel.actions["run"]({})  # the user's own click: no question
    assert state["last"]["passed"] is False
    assert state["last"]["failures"][0]["name"].endswith("test_add")
    assert any(p["running"] for p in pushed) and not pushed[-1]["running"]


def test_summaries_of_other_runners():
    tr = plugin("test_runner")
    summarize = type(tr).__init__.__globals__["summarize"]
    cargo = "running 2 tests\ntest a ... ok\ntest b ... FAILED\n\nfailures:\n---- b stdout ----\nthread panicked at src/lib.rs:4\n\ntest result: FAILED. 1 passed; 1 failed;"
    found = summarize(cargo, "cargo", 101)
    assert not found["passed"] and found["failures"]
    assert found["counts"]["failed"] == 1
    assert summarize("all good, 0 failed, error handling ok", "generic", 0)["failures"] == []


# -- git-changes ---------------------------------------------------------------------------


def test_git_changes_lists_and_diffs(repo):
    gc = plugin("git_changes")
    [tool] = gc.tools(repo)
    assert "No changes since the last commit" in tool.run()
    (repo / "app.py").write_text("def add(a, b):\n    return a + b + 0\n")
    (repo / "new.txt").write_text("one\ntwo\n")
    (repo / ".env").write_text("SECRET=1\n")  # ignored: not listed
    out = tool.run()
    assert "modified  app.py +1 -1" in out
    assert "new       new.txt +2" in out
    assert ".env" not in out
    diff = tool.run(path="app.py")
    assert "+    return a + b + 0" in diff
    assert "+two" in tool.run(path="new.txt")
    assert "outside the repository" in tool.run(path="../x")
    [panel] = gc.panels(repo)
    status = panel.actions["status"]({})
    assert status["branch"] == "main" and len(status["files"]) == 2
    assert panel.actions["diff"]({"path": "../../etc/passwd"})["error"]


def test_git_changes_outside_a_repository(tmp_path):
    [tool] = plugin("git_changes").tools(tmp_path)
    assert "Not a git repository" in tool.run() or "git" in tool.run().lower()


# -- secret-guard --------------------------------------------------------------------------

KEY = "sk-proj-" + "a1B2c3D4e5F6g7H8i9J0" * 2


def test_secret_guard_blocks_secrets_in_tracked_files(repo):
    sg = plugin("secret_guard")
    sg.tools(repo)
    blocked = sg.before_tool_call("write_file", {"path": "config.py", "content": f'API_KEY = "{KEY}"\n'})
    assert blocked and blocked["block"] and "config.py" in blocked["reason"]
    assert sg.before_tool_call("write_file", {"path": ".env", "content": f"API_KEY={KEY}\n"}) is None  # ignored file
    for placeholder in ('API_KEY = "your-api-key-here"', 'token = "${GITHUB_TOKEN}"', 'password = "<password>"',
                        'api_key = "sk-xxxxxxxxxxxxxxxxxxxxxxxx"'):
        assert sg.before_tool_call("write_file", {"path": "c.py", "content": placeholder}) is None, placeholder
    edit = sg.before_tool_call("edit_file", {"path": "app.py", "edits": [{"old_text": "a", "new_text": f"t = '{KEY}'"}]})
    assert edit and edit["block"]
    real_password = sg.before_tool_call("write_file", {"path": "db.py", "content": 'DB_PASSWORD = "Tr0ub4dor&3xyzzy9"'})
    assert real_password and "DB_PASSWORD" in real_password["reason"]
    (repo / ".agents").mkdir()
    (repo / ".agents" / "secret-guard-allow").write_text("tests/fixtures/*\n")
    assert sg.before_tool_call("write_file", {"path": "tests/fixtures/k.py", "content": f'k = "{KEY}"'}) is None


def test_secret_guard_on_git_add_and_commit(repo):
    sg = plugin("secret_guard")
    sg.tools(repo)
    (repo / "id_rsa").write_text("x")
    assert sg.before_tool_call("run_shell", {"command": "git add -A && git commit -m x"})["block"]
    assert sg.before_tool_call("run_shell", {"command": "git add id_rsa"})["block"]
    assert sg.before_tool_call("run_shell", {"command": "git add app.py"}) is None
    (repo / "id_rsa").unlink()

    (repo / "settings.py").write_text(f'TOKEN = "{KEY}"\n')
    git(repo, "add", "settings.py")
    blocked = sg.before_tool_call("run_shell", {"command": 'git commit -m "settings"'})
    assert blocked and "settings.py:1" in blocked["reason"]
    git(repo, "reset", "-q")
    (repo / "settings.py").write_text('TOKEN = os.environ["TOKEN"]\n')
    git(repo, "add", "settings.py")
    assert sg.before_tool_call("run_shell", {"command": 'git commit -m "settings"'}) is None
    # -a commits tracked changes that aren't staged yet
    git(repo, "commit", "-q", "-m", "s")
    (repo / "app.py").write_text(f'KEY = "{KEY}"\n')
    assert sg.before_tool_call("run_shell", {"command": 'git commit -am "oops"'})["block"]
    assert sg.before_tool_call("run_shell", {"command": "ls -la"}) is None


# -- notify-done ---------------------------------------------------------------------------


class Hook(BaseHTTPRequestHandler):
    received: list = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        Hook.received.append((self.path, body))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def hook_server():
    Hook.received = []
    server = HTTPServer(("127.0.0.1", 0), Hook)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def wait_for(predicate, seconds=5):
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_notify_done_after_a_long_turn(tmp_path, monkeypatch, hook_server):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    (tmp_path / "notify-done.json").write_text(json.dumps({
        "after_seconds": 0, "desktop": False, "webhook": hook_server + "/hook", "ntfy": hook_server + "/topic",
    }))
    nd = plugin("notify_done")
    nd.tools(tmp_path / "myproject")

    class S:
        name = "fix-bug"

    nd.on_turn_start(S)
    nd.on_turn_end(S, "Done: the secret reply")
    assert wait_for(lambda: len(Hook.received) == 2)
    paths = {path.split("?")[0]: (path, body) for path, body in Hook.received}
    hook = json.loads(paths["/hook"][1])
    assert hook["title"] == "Quark finished · myproject"
    assert "fix-bug" in hook["message"] and "secret reply" not in hook["message"]  # not sent unless asked
    assert "title=Quark+finished" in paths["/topic"][0]


def test_notify_done_skips_short_turns_and_offers_notify_me(tmp_path, monkeypatch, hook_server):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setenv("QUARK_NOTIFY_WEBHOOK", hook_server + "/w")
    (tmp_path / "notify-done.json").write_text(json.dumps({"after_seconds": 60, "desktop": False}))
    nd = plugin("notify_done")
    [tool] = nd.tools(tmp_path)

    class S:
        name = "default"

    nd.on_turn_start(S)
    nd.on_turn_end(S, "quick")
    assert tool.run(message="Tests pass") == "Sent: webhook"
    assert wait_for(lambda: Hook.received)
    assert len(Hook.received) == 1 and json.loads(Hook.received[0][1])["message"] == "Tests pass"
    monkeypatch.delenv("QUARK_NOTIFY_WEBHOOK")
    assert "No notification channel" in tool.run(message="x")


# -- sqlite-browser ------------------------------------------------------------------------


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "data" / "shop.db"
    path.parent.mkdir()
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT, price REAL)")
        conn.executemany("INSERT INTO items (name, price) VALUES (?, ?)", [(f"item {i}", i * 1.5) for i in range(300)])
    (tmp_path / "notes.db").write_text("not sqlite")
    return path


def test_sqlite_browser_reads_and_never_writes(tmp_path, db):
    sb = plugin("sqlite_browser")
    [tool] = sb.tools(tmp_path)
    assert tool.run() == "Databases in the project:\ndata/shop.db"
    assert "table items (300 rows): id INTEGER PK, name TEXT, price REAL" in tool.run(path="data/shop.db")
    out = tool.run(path="data/shop.db", sql="SELECT name, price FROM items WHERE id <= 2")
    assert out.splitlines() == ["name | price", "item 0 | 0.0", "item 1 | 1.5"]
    assert "only the first 200 rows" in tool.run(path="data/shop.db", sql="SELECT * FROM items")
    for sql in ("DELETE FROM items", "DROP TABLE items", "INSERT INTO items (name) VALUES ('x')",
                f"ATTACH DATABASE '{tmp_path / 'other.db'}' AS o", "PRAGMA journal_mode=DELETE; DELETE FROM items"):
        assert tool.run(path="data/shop.db", sql=sql).startswith("Error"), sql
    assert not (tmp_path / "other.db").exists()
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 300
    assert "isn't an SQLite database" in tool.run(path="notes.db")
    assert "outside the project" in tool.run(path="../x.db")
    type(tool).run.__globals__["MAX_SECONDS"] = 1
    slow = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT count(*) FROM c"
    assert "stopped" in tool.run(path="data/shop.db", sql=slow)


def test_sqlite_browser_panel(tmp_path, db):
    [panel] = plugin("sqlite_browser").panels(tmp_path)
    assert panel.actions["databases"]({}) == {"databases": ["data/shop.db"]}
    assert panel.actions["describe"]({"path": "data/shop.db"})["tables"][0]["rows"] == 300
    result = panel.actions["query"]({"path": "data/shop.db", "sql": "SELECT count(*) AS n FROM items"})
    assert result == {"columns": ["n"], "rows": [[300]], "more": False}
    assert "error" in panel.actions["query"]({"path": "data/shop.db", "sql": "DELETE FROM items"})


def test_panels_have_a_terminal_version_where_quark_has_them(tmp_path, db):
    import inspect

    from quark.plugins import Panel

    if "text" not in inspect.signature(Panel.__init__).parameters:
        pytest.skip("this Quark has no terminal panels")
    make_python_project(tmp_path)
    for name in ("test_runner", "git_changes", "sqlite_browser"):
        [panel] = plugin(name).panels(tmp_path)
        assert isinstance(panel.text(), str) and panel.text().strip(), name
    [panel] = plugin("sqlite_browser").panels(tmp_path)
    assert "items (300 rows)" in panel.text()
