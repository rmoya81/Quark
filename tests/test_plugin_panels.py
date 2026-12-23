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
    (tmp_path / "a.py").write_text("x = 1  # TODO: tidy this\n# FIXME broken edge case\nprint('TODO not a note')\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "b.js").write_text("// TODO skipped\n")
    found = module.find_notes(tmp_path)
    assert [(n["file"], n["line"], n["tag"], n["text"]) for n in found["notes"]] == [
        ("a.py", 1, "TODO", "tidy this"),
        ("a.py", 2, "FIXME", "broken edge case"),
    ]
    (panel,) = module.PLUGIN.panels(tmp_path)
    assert panel.actions["scan"]({})["notes"][0]["tag"] == "TODO"
    assert "a.py:2  FIXME" in module.FindTodos(tmp_path).run(tag="FIXME")
