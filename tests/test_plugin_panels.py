"""Plugin panels: what a plugin shows in quark web and the desktop app (quark.plugins.Panel)."""

import importlib.util
import json
from pathlib import Path

import pytest

from quark.plugins import Panel, Plugin, panels_from_plugins
from quark.tools.base import ToolRegistry
from quark.webui import APP_CSP, PANEL_CSP, PANEL_FRAME, STATIC_DIR
from tests.test_server import call, make_server

ROOT = Path(__file__).resolve().parent.parent


class Board(Plugin):
    name = "board"

    def __init__(self):
        self.seen = []

    def tools(self, workspace):
        return []

    def panels(self, workspace):
        def add(args):
            self.seen.append(args)
            return {"sum": args["a"] + args["b"]}

        def fail(args):
            raise RuntimeError("broken on purpose")

        return [
            Panel("main", "Board", "<p>hi</p>", actions={"add": add, "fail": fail, "huge": lambda a: "x" * 600_000,
                                                         "odd": lambda a: object()}),
        ]


class Broken(Plugin):
    name = "broken"

    def tools(self, workspace):
        return []

    def panels(self, workspace):
        raise RuntimeError("no panels for you")


def server_with(tmp_path, monkeypatch, *plugins):
    registry = ToolRegistry()
    registry.plugins = list(plugins)
    return make_server(tmp_path, monkeypatch, [], tools=registry)


def test_panel_ids_are_checked():
    for bad in ("", "Has Space", "../x", "a" * 41, "UPPER"):
        with pytest.raises(ValueError):
            Panel(bad, "t", "")
    assert Panel("ok-1_x", "", "").title == "ok-1_x"


def test_panel_page_from_a_file_and_size_limit(tmp_path):
    page = tmp_path / "p.html"
    page.write_text("<b>file</b>")
    assert Panel("p", "P", page).page() == "<b>file</b>"
    page.write_text("x" * (512 * 1024 + 1))
    with pytest.raises(ValueError, match="too large"):
        Panel("p", "P", page).page()


def test_a_plugin_whose_panels_fail_is_skipped(tmp_path, capsys):
    found = panels_from_plugins([Broken(), Board()], tmp_path)
    assert list(found) == [("board", "main")]
    assert "no panels for you" in capsys.readouterr().err


def test_the_server_lists_panels_and_serves_their_page(tmp_path, monkeypatch):
    server, out, _ = server_with(tmp_path, monkeypatch, Board())
    ready = out.events("ready")[0]
    assert ready["panels"] == [{"plugin": "board", "id": "main", "title": "Board", "icon": "panel"}]
    assert call(server, out, "panel_page", plugin="board", panel="main")["result"] == {"html": "<p>hi</p>"}
    assert "No panel" in call(server, out, "panel_page", request_id=2, plugin="board", panel="nope")["error"]["message"]


def test_panel_calls_reach_only_that_panels_actions(tmp_path, monkeypatch):
    board = Board()
    server, out, _ = server_with(tmp_path, monkeypatch, board)
    reply = call(server, out, "panel_call", plugin="board", panel="main", action="add", args={"a": 2, "b": 3})
    assert reply["result"] == {"result": {"sum": 5}}
    # Not another method of the plugin, nor of Quark.
    for i, action in enumerate(("tools", "panels", "__init__", "approve", "send"), start=2):
        err = call(server, out, "panel_call", request_id=i, plugin="board", panel="main", action=action)["error"]
        assert "no action" in err["message"]
    assert board.seen == [{"a": 2, "b": 3}]


def test_panel_call_errors_are_reported_not_raised(tmp_path, monkeypatch):
    server, out, _ = server_with(tmp_path, monkeypatch, Board())
    assert "broken on purpose" in call(server, out, "panel_call", plugin="board", panel="main", action="fail")["error"]["message"]
    assert "at most" in call(server, out, "panel_call", request_id=2, plugin="board", panel="main", action="huge")["error"]["message"]
    assert "isn't JSON" in call(server, out, "panel_call", request_id=3, plugin="board", panel="main", action="odd")["error"]["message"]
    big = {"text": "y" * 70_000}
    assert "at most" in call(server, out, "panel_call", request_id=4, plugin="board", panel="main", action="add", args=big)["error"]["message"]
    assert "object" in call(server, out, "panel_call", request_id=5, plugin="board", panel="main", action="add", args=[1])["error"]["message"]


def test_push_reaches_the_client_as_an_event(tmp_path, monkeypatch):
    board = Board()
    server, out, _ = server_with(tmp_path, monkeypatch, board)
    _, panel = server._panels[("board", "main")]
    panel.push({"count": 3})
    assert out.wait_for("panel_push")[0] == {"plugin": "board", "panel": "main", "data": {"count": 3}}


def test_no_panels_without_plugins(tmp_path, monkeypatch):
    server, out, _ = make_server(tmp_path, monkeypatch, [])
    assert out.events("ready")[0]["panels"] == []
    assert "No panel" in call(server, out, "panel_page", plugin="x", panel="y")["error"]["message"]


def test_the_frame_is_sandboxed_without_network():
    # Served with its own origin (sandbox without allow-same-origin) and no way to reach a server.
    assert "sandbox allow-scripts;" in PANEL_CSP and "allow-same-origin" not in PANEL_CSP
    for directive in ("default-src 'none'", "connect-src 'none'", "form-action 'none'", "base-uri 'none'"):
        assert directive in PANEL_CSP
    assert "frame-src 'self'" in APP_CSP  # the frame can't be sent to another site
    shell = (ROOT / "desktop" / "web" / PANEL_FRAME).read_text()
    assert shell == (STATIC_DIR / PANEL_FRAME).read_text()  # the build carries the same file
    assert "e.source !== parent" in shell


def test_the_desktop_app_serves_the_frame_with_the_same_policy():
    rust = (ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text()
    assert "quarkpanel" in rust and "panel-frame.html" in rust
    same = PANEL_CSP.split("; frame-ancestors")[0]
    assert f'PANEL_CSP: &str = "{same}; frame-ancestors' in rust
    conf = json.loads((ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text())
    assert "frame-src quarkpanel: http://quarkpanel.localhost" in conf["app"]["security"]["csp"]


def test_the_example_plugin_finds_notes(tmp_path):
    spec = importlib.util.spec_from_file_location("todo_board", ROOT / "examples" / "plugins" / "todo_board.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / "a.py").write_text(
        "x = 1  # TODO: tidy this\n# FIXME broken edge case\nprint('TODO not a note')\n"
        "sample = 'y = 2  # TODO: inside a string'\nother = \"it's # FIXME too\"\nz = 'a\\'b'  # HACK: after an escaped quote\n"
    )
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "b.js").write_text("// TODO skipped\n")
    found = module.find_notes(tmp_path)
    assert [(n["file"], n["line"], n["tag"], n["text"]) for n in found["notes"]] == [
        ("a.py", 1, "TODO", "tidy this"),
        ("a.py", 2, "FIXME", "broken edge case"),
        ("a.py", 6, "HACK", "after an escaped quote"),
    ]
    (panel,) = module.PLUGIN.panels(tmp_path)
    assert panel.actions["scan"]({})["notes"][0]["tag"] == "TODO"
    assert "a.py:2  FIXME" in module.FindTodos(tmp_path).run(tag="FIXME")


# --- a project's own plugins need trusting before `auto` loads them -----------------------------

PLUGIN_SOURCE = """
from quark.plugins import Plugin
class P(Plugin):
    name = "{name}"
    def tools(self, workspace):
        return []
PLUGIN = P()
"""


def _plugin_dirs(tmp_path):
    from quark.plugins import load_plugins  # noqa: F401 - imported for the tests below

    user_dir, workspace = tmp_path / "home", tmp_path / "project"
    (user_dir / "plugins").mkdir(parents=True)
    (workspace / ".agents" / "plugins").mkdir(parents=True)
    (user_dir / "plugins" / "mine.py").write_text(PLUGIN_SOURCE.format(name="mine"))
    (workspace / ".agents" / "plugins" / "theirs.py").write_text(PLUGIN_SOURCE.format(name="theirs"))
    return user_dir, workspace


def test_auto_loads_your_plugins_but_not_an_untrusted_projects(tmp_path, capsys):
    from quark.plugins import load_plugins

    user_dir, workspace = _plugin_dirs(tmp_path)
    assert [p.name for p in load_plugins(workspace, user_dir, "auto")] == ["mine"]
    assert "quark plugin trust" in capsys.readouterr().err


def test_trusted_project_plugins_load_until_they_change(tmp_path):
    from quark.plugins import load_plugins, project_plugins_trusted, trust_project_plugins, untrust_project_plugins

    user_dir, workspace = _plugin_dirs(tmp_path)
    assert trust_project_plugins(workspace, user_dir)
    assert [p.name for p in load_plugins(workspace, user_dir, "auto")] == ["mine", "theirs"]
    # A git pull, the agent or anyone else changing a file: not trusted any more.
    (workspace / ".agents" / "plugins" / "theirs.py").write_text(PLUGIN_SOURCE.format(name="changed"))
    assert not project_plugins_trusted(workspace, user_dir)
    assert [p.name for p in load_plugins(workspace, user_dir, "auto")] == ["mine"]
    trust_project_plugins(workspace, user_dir)
    # A new file counts as a change too.
    (workspace / ".agents" / "plugins" / "extra.py").write_text(PLUGIN_SOURCE.format(name="extra"))
    assert [p.name for p in load_plugins(workspace, user_dir, "auto")] == ["mine"]
    trust_project_plugins(workspace, user_dir)
    assert untrust_project_plugins(workspace, user_dir)
    assert [p.name for p in load_plugins(workspace, user_dir, "auto")] == ["mine"]


def test_trust_is_per_project_folder(tmp_path):
    from quark.plugins import load_plugins, trust_project_plugins

    user_dir, workspace = _plugin_dirs(tmp_path)
    trust_project_plugins(workspace, user_dir)
    other = tmp_path / "clone"
    (other / ".agents" / "plugins").mkdir(parents=True)
    (other / ".agents" / "plugins" / "theirs.py").write_text((workspace / ".agents" / "plugins" / "theirs.py").read_text())
    assert [p.name for p in load_plugins(other, user_dir, "auto")] == ["mine"]


def test_ask_mode_still_asks_for_every_plugin(tmp_path):
    from quark.plugins import load_plugins

    user_dir, workspace = _plugin_dirs(tmp_path)
    asked = []
    loaded = load_plugins(workspace, user_dir, "ask", confirm=lambda names: asked.append(names) or True)
    assert asked == ["mine.py, theirs.py"] and [p.name for p in loaded] == ["mine", "theirs"]


def test_the_server_says_which_project_plugins_didnt_load(tmp_path, monkeypatch):
    from quark import config

    user_dir, workspace = _plugin_dirs(tmp_path)
    monkeypatch.setattr(config, "CONFIG_DIR", user_dir)
    monkeypatch.setenv("QUARK_PLUGINS_MODE", "auto")
    server, out, _ = make_server(tmp_path, monkeypatch, [])
    server.workspace = workspace
    assert server.info()["untrusted_plugins"] == ["theirs.py"]
    monkeypatch.setenv("QUARK_PLUGINS_MODE", "off")
    assert server.info()["untrusted_plugins"] == []


def test_quark_plugin_trust_command(tmp_path, monkeypatch, capsys):
    from quark import cli, config
    from quark.plugins import project_plugins_trusted

    user_dir, workspace = _plugin_dirs(tmp_path)
    monkeypatch.setattr(config, "CONFIG_DIR", user_dir)
    monkeypatch.setenv("QUARK_PLUGINS_MODE", "auto")
    run = lambda *argv: cli.main(["--workspace", str(workspace), "plugin", *argv])  # noqa: E731
    run("list")
    assert "NOT trusted" in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert run("trust") == 1 and not project_plugins_trusted(workspace, user_dir)
    assert run("trust", "--yes") == 0 and project_plugins_trusted(workspace, user_dir)
    run("list")
    assert "project, trusted" in capsys.readouterr().out
    assert run("untrust") == 0 and not project_plugins_trusted(workspace, user_dir)


# --- the template, the board's push and the terminal's version -----------------------------------

def _load(path, name="loaded_plugin"):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_plugin_init_panel_template_works(tmp_path):
    from quark.plugins import scaffold_plugin

    path = scaffold_plugin("My board", tmp_path / "plugins", panel=True)
    assert path.name == "my-board.py"
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "notes.txt").write_text("x")
    (panel,) = _load(path).PLUGIN.panels(tmp_path / "project")
    assert (panel.id, panel.title) == ("my-board", "My Board")
    assert panel.actions["summary"]({}) == {"headline": "1 entries in project", "items": ["notes.txt"]}
    assert panel.text() == "1 entries in project\n\n- notes.txt"
    page = panel.page()
    assert 'quark.call("summary")' in page and 'quark.on("push", load)' in page
    assert "textContent" in page and "innerHTML" not in page


def test_plugin_init_panel_from_the_cli(tmp_path, monkeypatch, capsys):
    from quark import cli

    monkeypatch.chdir(tmp_path)
    assert cli.main(["plugin", "init", "stats", "--panel"]) in (0, None)
    text = (tmp_path / ".agents" / "plugins" / "stats.py").read_text()
    assert "Panel(" in text and "class StatsPlugin(Plugin)" in text
    assert "make the panel show what you need" in capsys.readouterr().out


def test_the_board_pushes_when_quark_changes_a_file(tmp_path):
    import time

    module = _load(ROOT / "examples" / "plugins" / "todo_board.py", "todo_board_push")
    board = module.TodoBoard()
    (tmp_path / "a.py").write_text("# TODO: first\n")
    (panel,) = board.panels(tmp_path)
    pushed = []
    panel._listeners.append(pushed.append)
    board.on_tool_result("read_file", {"path": "a.py"}, "...")  # reading changes nothing
    (tmp_path / "a.py").write_text("# TODO: first\n# FIXME: second\n")
    board.on_tool_result("edit_file", {"path": "a.py"}, "ok")
    deadline = time.monotonic() + 5
    while not pushed and time.monotonic() < deadline:
        time.sleep(0.02)
    assert len(pushed) == 1
    assert [n["tag"] for n in pushed[0]["notes"]] == ["TODO", "FIXME"]
    text = panel.text()
    assert "2 notes in 1 files" in text and "**a.py**" in text and "`FIXME` line 2: second" in text


async def test_tui_panel_command_shows_the_terminal_version(tmp_path, monkeypatch):
    from textual.containers import VerticalScroll
    from textual.widgets import Markdown

    from tests.test_tui import make_app
    from quark.tui import PromptArea

    shown = {"text": "first version"}

    class Stats(Plugin):
        name = "stats"

        def tools(self, workspace):
            return []

        def panels(self, workspace):
            self.panel = Panel("stats", "Stats", "<p>x</p>", text=lambda: shown["text"])
            return [self.panel, Panel("web-only", "Web only", "<p>y</p>")]

    plugin = Stats()
    app = make_app(tmp_path, monkeypatch)
    app.agent.tools.plugins = [plugin]

    async def command(pilot, text):
        await pilot.press(*text)
        await pilot.press("enter")
        await pilot.pause()

    async with app.run_test() as pilot:
        pane = app.query_one("#panel", VerticalScroll)
        assert not pane.display
        await command(pilot, "/panel")
        assert app.query_one("#prompt", PromptArea).value == ""
        await command(pilot, "/panel web-only")
        assert not pane.display
        await command(pilot, "/panel stats")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert pane.display
        assert "first version" in app.query_one("#panel-body", Markdown).source
        shown["text"] = "after a push"
        plugin.panel.push({})  # from the UI thread here; a hook's thread in real use
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "after a push" in app.query_one("#panel-body", Markdown).source
        await command(pilot, "/panel off")
        assert not pane.display
