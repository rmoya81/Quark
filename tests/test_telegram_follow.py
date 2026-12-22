"""`quark telegram` follows `quark web`: when the conversation is open in a web core, the bot
sends its requests there and shows that core's events, so there is one agent, not two."""

from __future__ import annotations

import json
import sys
import time

import pytest

from quark import webui
from tests.test_telegram import OWNER, make_bridge, run_until
from tests.test_webui import request, server  # noqa: F401 - the fixture

# A core that answers `send` like quark serve (turn_start, the reply, delta, turn_end), asks a
# permission for a message with "ask" in it, and prints what it's told to ({"emit": [...]}).
FOLLOW_CORE = r"""
import json, sys
def out(o): print(json.dumps(o), flush=True)
out({"event": "ready", "data": {"session": "default"}})
n, pending = 0, None
for line in sys.stdin:
    msg = json.loads(line)
    if "emit" in msg:
        for e in msg["emit"]: out(e)
        continue
    m, p = msg.get("method"), msg.get("params") or {}
    if m == "send":
        n += 1; t = f"t{n}"
        out({"event": "turn_start", "data": {"turn": t, "text": p.get("text", "")}})
        out({"id": msg["id"], "result": {"turn": t}})
        if "ask" in p.get("text", ""):
            pending = t
            out({"event": "approval_request", "data": {"id": "a1", "question": "Run?", "detail": "ls", "rule": "run_shell(ls)"}})
            continue
        out({"event": "delta", "data": {"turn": t, "text": "echo: " + p["text"]}})
        out({"event": "turn_end", "data": {"turn": t, "text": "echo: " + p["text"]}})
    elif m == "approve":
        out({"id": msg["id"], "result": {}})
        out({"event": "approval_done", "data": {"id": p["id"], "approved": p["approved"]}})
        out({"event": "turn_end", "data": {"turn": pending, "text": "approved" if p["approved"] else "denied" + (": " + p["note"] if p.get("note") else "")}})
    else:
        out({"id": msg["id"], "result": {"method": m}})
"""


@pytest.fixture
def web(server, tmp_path, monkeypatch):
    script = tmp_path / "follow_core.py"
    script.write_text(FOLLOW_CORE)
    monkeypatch.setenv("QUARK_CORE_COMMAND", f"{sys.executable} {script}")
    monkeypatch.setattr(webui, "read_token", lambda: "secret-token")
    return server


def open_page(srv, client, workspace):
    _, res = request(srv, "POST", f"/api/start?client={client}", body=json.dumps({"workspace": str(workspace)}))
    assert res.status == 204
    core = srv.cores.get(client)
    deadline = time.monotonic() + 5
    while core.session != "default":
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return core


def bot(tmp_path, monkeypatch, srv, **settings):
    # No model answers locally: anything the bot's own agent did would fail the test.
    bridge, api, agent = make_bridge(
        tmp_path, monkeypatch, [],
        settings={"web_local": f"http://localhost:{srv.server_address[1]}", **settings},
    )
    bridge.workspace = tmp_path
    bridge.chat = OWNER
    return bridge, api, agent


def test_the_bot_follows_the_web_core_that_has_its_conversation(web, tmp_path, monkeypatch):
    core = open_page(web, "page", tmp_path)
    bridge, api, agent = bot(tmp_path, monkeypatch, web)
    api.push_text("hi there")
    run_until(bridge, api, lambda: any("echo: hi there" in t for t in api.edits() + api.sent()))
    assert any("open in quark web" in t for t in api.sent())
    assert bridge.follower is not None and bridge.follower.core_id == core.id
    assert agent.session.messages == []  # the bot's own agent did nothing
    assert len(core.clients) == 2  # the page and the bot


def test_permissions_of_the_bots_turn_are_answered_there(web, tmp_path, monkeypatch):
    open_page(web, "page", tmp_path)
    bridge, api, agent = bot(tmp_path, monkeypatch, web)
    api.push_text("please ask first")
    run_until(bridge, api, lambda: bool(api.keyboards()))
    api.push_button("ap:a1:1")
    run_until(bridge, api, lambda: any(t.strip() == "approved" for t in api.edits()))  # the turn's answer
    assert any(t.startswith("Run?") and "ls" in t for t in api.edits())  # the card keeps the question
    assert agent.session.messages == []


def test_turns_from_other_screens_stay_out_unless_mirror(web, tmp_path, monkeypatch):
    core = open_page(web, "page", tmp_path)
    bridge, api, _ = bot(tmp_path, monkeypatch, web)
    api.push_text("hello")
    run_until(bridge, api, lambda: any("echo: hello" in t for t in api.edits() + api.sent()))
    before = len(api.calls)
    core.send("page", json.dumps({"id": 1, "method": "send", "params": {"text": "from the computer"}}))
    time.sleep(0.5)
    bridge.pump_events(timeout=0.2)
    assert all("from the computer" not in json.dumps(p) for _, p in api.calls[before:])
    bridge.mirror = True
    core.send("page", json.dumps({"id": 2, "method": "send", "params": {"text": "second from the computer"}}))
    run_until(bridge, api, lambda: any("echo: second from the computer" in t for t in api.sent()))
    mirrored = [t for t in api.sent() if "echo: second" in t]
    assert len(mirrored) == 1 and "second from the computer" in mirrored[0]  # headed by the question


def test_the_bot_lets_go_when_no_page_shows_it_and_answers_alone_again(web, tmp_path, monkeypatch):
    core = open_page(web, "page", tmp_path)
    bridge, api, _ = bot(tmp_path, monkeypatch, web)
    bridge._follow_check(force=True)
    assert bridge.follower is not None
    request(web, "POST", "/api/stop?client=page")  # the page closes
    bridge._follow_check(force=True)
    assert bridge.follower is None
    assert any("answers here on its own" in t for t in api.sent())
    core.process.wait(timeout=5)  # idle and nobody left on it: it stops, as when the last page goes
    assert core.id not in web.cores.cores


def test_if_the_web_core_stops_the_bots_turn_ends_and_it_goes_on_alone(web, tmp_path, monkeypatch):
    core = open_page(web, "page", tmp_path)
    bridge, api, _ = bot(tmp_path, monkeypatch, web)
    api.push_text("please ask first")
    run_until(bridge, api, lambda: bool(api.keyboards()))
    core.process.kill()
    run_until(bridge, api, lambda: any("stopped before answering" in t for t in api.edits() + api.sent()))
    assert bridge.follower is None


def test_switching_conversation_in_the_bot_lets_go_of_the_web_core(web, tmp_path, monkeypatch):
    open_page(web, "page", tmp_path)
    bridge, api, agent = bot(tmp_path, monkeypatch, web)
    bridge._follow_check(force=True)
    assert bridge.follower is not None
    api.push_text("/new other")
    run_until(bridge, api, lambda: agent.session.name == "other")
    assert bridge.follower is None


def test_without_quark_web_the_bot_answers_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(webui, "read_token", lambda: "secret-token")
    from quark.providers.base import CompletionResult as Reply

    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [Reply(content="local answer")],
                                     settings={"web_local": "http://localhost:9"})
    api.push_text("hi")
    run_until(bridge, api, lambda: "local answer" in api.edits())
    assert bridge.follower is None


# -- the terminal UI's turns (webclient.run_turn)


def test_a_turn_from_the_terminal_runs_in_the_web_core(web, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from quark import config, webclient

    core = open_page(web, "page", tmp_path)
    monkeypatch.setattr(config, "load_saved_config", lambda: {"web_local": f"http://localhost:{web.server_address[1]}"})
    tools = SimpleNamespace(get=lambda name: SimpleNamespace(workspace=tmp_path) if name == "read_file" else None)
    agent = SimpleNamespace(tools=tools, session=SimpleNamespace(name="default", path=tmp_path / "default.json"))
    found = webclient.owner_of(agent)
    assert found is not None and found[1] == core.id
    deltas, asked = [], []
    answer = webclient.run_turn(*found, "hello", on_delta=deltas.append)
    assert answer == "echo: hello" and deltas == ["echo: hello"]
    answer = webclient.run_turn(*found, "ask me", confirm=lambda q, d: asked.append((q, d, webclient.offered_rule())) or False)
    assert asked == [("Run?", "ls", "run_shell(ls)")] and answer == "denied"  # with the rule the core offered
    assert webclient.offered_rule() is None
    assert core.clients == {"page"}  # the terminal let go after each turn
    agent.session.name = "another"
    assert webclient.owner_of(agent) is None
    monkeypatch.setattr(config, "load_saved_config", lambda: {"web_follow": False})
    agent.session.name = "default"
    assert webclient.owner_of(agent) is None


def test_a_turn_from_the_terminal_fails_cleanly_if_the_core_stops(web, tmp_path):
    from quark import webclient

    core = open_page(web, "page", tmp_path)
    client = webclient.WebClient(web.server_address[1])

    def kill(question, detail):
        core.process.kill()
        time.sleep(0.5)
        return True

    with pytest.raises(webclient.WebError):
        webclient.run_turn(client, core.id, "ask me", confirm=kill)


def test_tell_it_what_to_do_from_the_terminal_reaches_the_web_core(web, tmp_path):
    from quark import webclient
    from quark.tools.base import deny_with

    core = open_page(web, "page", tmp_path)
    client = webclient.WebClient(web.server_address[1])

    def tell(question, detail):
        deny_with("use make clean")  # what the terminal's dialog does with the typed text
        return False

    assert webclient.run_turn(client, core.id, "ask me", confirm=tell) == "denied: use make clean"
