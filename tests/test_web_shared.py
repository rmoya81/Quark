"""`quark web`: cores that outlive their pages, one core per conversation, and event replay."""

from __future__ import annotations

import json
import sys
import time

import pytest

from quark import webui
from tests.test_webui import read_events, request, server  # noqa: F401 - the fixture

# Prints what it's told to (`{"emit": [lines]}`, no id) and answers requests with an echo.
SCRIPTED_CORE = (
    "import json, sys\n"
    "for line in sys.stdin:\n"
    "    msg = json.loads(line)\n"
    "    for out in msg.get('emit', []):\n"
    "        print(json.dumps(out), flush=True)\n"
    "    if 'id' in msg:\n"
    "        print(json.dumps({'id': msg['id'], 'result': {'method': msg.get('method'), 'params': msg.get('params')}}), flush=True)\n"
)


@pytest.fixture
def scripted(tmp_path, monkeypatch):
    script = tmp_path / "scripted_core.py"
    script.write_text(SCRIPTED_CORE)
    monkeypatch.setenv("QUARK_CORE_COMMAND", f"{sys.executable} {script}")


def emit(srv, client, *events):
    lines = [{"event": event, "data": data} for event, data in events]
    _, res = request(srv, "POST", f"/api/send?client={client}", body=json.dumps({"emit": lines}))
    assert res.status == 204


def ask(srv, client, request_id, method, **params):
    body = json.dumps({"id": request_id, "method": method, "params": params})
    _, res = request(srv, "POST", f"/api/send?client={client}", body=body)
    assert res.status == 204


def attach(srv, client, core_id):
    _, res = request(srv, "POST", f"/api/attach?client={client}", body=json.dumps({"core": core_id}))
    assert res.status == 200
    return json.loads(res.read())


def stream(srv, client, since=None, last_id=None):
    path = f"/api/events?client={client}" + (f"&since={since}" if since is not None else "")
    headers = {"Last-Event-ID": str(last_id)} if last_id is not None else {}
    conn, res = request(srv, "GET", path, headers=headers)
    assert res.status == 200
    return conn, res


def read_with_ids(res, count):
    events, seq, kind = [], None, None
    while len(events) < count:
        line = res.fp.readline().decode().rstrip("\n")
        if line.startswith("id: "):
            seq = int(line[4:])
        elif line.startswith("event: "):
            kind = line[7:]
        elif line.startswith("data: "):
            events.append((seq, kind, json.loads(line[6:])))
    return events


def wait_until(check, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def start(srv, client):
    _, res = request(srv, "POST", f"/api/start?client={client}", body="{}")
    assert res.status == 204
    return srv.cores.get(client)


def test_replies_go_only_to_the_page_that_asked(server, scripted):
    core = start(server, "a")
    attach(server, "b", core.id)
    _, a_events = stream(server, "a")
    _, b_events = stream(server, "b")
    ask(server, "a", 1, "info", who="a")
    ask(server, "b", 1, "info", who="b")
    emit(server, "a", ("notice", {"text": "for everyone"}))
    a_seen = [data for _, _, data in read_with_ids(a_events, 2)]
    b_seen = [data for _, _, data in read_with_ids(b_events, 2)]
    assert a_seen == [{"id": 1, "result": {"method": "info", "params": {"who": "a"}}}, {"event": "notice", "data": {"text": "for everyone"}}]
    assert b_seen == [{"id": 1, "result": {"method": "info", "params": {"who": "b"}}}, {"event": "notice", "data": {"text": "for everyone"}}]


def test_a_working_core_outlives_its_page(server, scripted, monkeypatch):
    monkeypatch.setattr(webui, "ORPHAN_GRACE", 0.0)
    core = start(server, "a")
    emit(server, "a", ("turn_start", {"turn": "t1"}))
    wait_until(lambda: core.busy)
    request(server, "POST", "/api/stop?client=a")  # the tab was closed
    core.last_seen -= 100
    time.sleep(6)  # more than one pass of the reaper
    assert core.process.poll() is None and core.id in server.cores.cores
    core.send("x", json.dumps({"emit": [{"event": "turn_end", "data": {"turn": "t1"}}]}))
    wait_until(lambda: not core.busy)
    core.last_seen -= 100
    wait_until(lambda: core.id not in server.cores.cores, timeout=10)  # done: now it goes


def test_a_pending_permission_keeps_the_core_too(server, scripted):
    core = start(server, "a")
    emit(server, "a", ("approval_request", {"id": "a1", "question": "Run?", "detail": "ls"}))
    wait_until(lambda: core.busy)
    emit(server, "a", ("approval_done", {"id": "a1", "approved": True}))
    wait_until(lambda: not core.busy)


def test_stopping_an_idle_core_or_forcing_one_stops_it(server, scripted):
    idle = start(server, "a")
    request(server, "POST", "/api/stop?client=a")
    idle.process.wait(timeout=5)
    working = start(server, "b")
    emit(server, "b", ("turn_start", {"turn": "t1"}))
    wait_until(lambda: working.busy)
    request(server, "POST", "/api/stop?client=b&force=1")  # "Stop it" in the page
    working.process.wait(timeout=5)


def test_a_core_followed_by_another_page_keeps_running_when_one_leaves(server, scripted):
    core = start(server, "a")
    attach(server, "b", core.id)
    request(server, "POST", "/api/stop?client=a&force=1")
    time.sleep(0.3)
    assert core.process.poll() is None and server.cores.get("b") is core


def test_a_shared_core_doesnt_move_to_another_conversation(server, scripted):
    core = start(server, "a")
    attach(server, "b", core.id)
    _, b_events = stream(server, "b")
    ask(server, "b", 7, "open_session", name="other")
    (_, _, reply), = read_with_ids(b_events, 1)
    assert reply == {"id": 7, "error": {"message": "Another screen has this conversation open.", "code": "shared"}}
    request(server, "POST", "/api/stop?client=b")
    _, a_events = stream(server, "a")
    ask(server, "a", 8, "open_session", name="other")  # alone again: allowed
    (_, _, reply), = read_with_ids(a_events, 1)
    assert reply["result"]["method"] == "open_session"


def test_one_conversation_one_core(server, scripted):
    first = start(server, "a")
    emit(server, "a", ("ready", {"session": "s1"}))
    wait_until(lambda: first.session == "s1")
    second = start(server, "b")
    _, b_events = stream(server, "b")
    # Asking to open it: refused with the core that has it.
    ask(server, "b", 1, "open_session", name="s1")
    (_, _, reply), = read_with_ids(b_events, 1)
    assert reply["error"]["code"] == "owned" and reply["error"]["core"] == first.id
    # Opening it anyway (at start, say): told to follow the other one.
    emit(server, "b", ("session_changed", {"session": "s1"}))
    seen = [data for _, _, data in read_with_ids(b_events, 2)]
    assert seen[1] == {"event": "session_shared", "data": {"core": first.id, "session": "s1"}}
    assert second.session == "s1"


def test_a_page_that_reconnects_gets_what_it_missed(server, scripted):
    start(server, "a")
    conn, events = stream(server, "a")
    emit(server, "a", ("notice", {"text": "one"}))
    (seq, _, data), = read_with_ids(events, 1)
    conn.close()  # the phone went to sleep
    emit(server, "a", ("notice", {"text": "two"}), ("notice", {"text": "three"}))
    time.sleep(0.2)
    _, events = stream(server, "a", last_id=seq)
    assert [d["data"]["text"] for _, _, d in read_with_ids(events, 2)] == ["two", "three"]
    _, events = stream(server, "a", since=seq + 1)
    assert [d["data"]["text"] for _, _, d in read_with_ids(events, 1)] == ["three"]


def test_too_long_away_asks_for_the_history_again(server, scripted, monkeypatch):
    monkeypatch.setattr(webui, "LOG_LINES", 3)
    start(server, "a")
    emit(server, "a", *[("notice", {"text": str(n)}) for n in range(6)])
    core = server.cores.get("a")
    wait_until(lambda: core.seq >= 6)
    _, events = stream(server, "a", since=0)
    seen = read_with_ids(events, 4)
    assert seen[0][2] == {"event": "resync", "data": {}}
    assert [d["data"]["text"] for _, _, d in seen[1:]] == ["3", "4", "5"]


def test_attaching_mid_task_replays_it_from_its_start(server, scripted):
    core = start(server, "a")
    emit(server, "a", ("notice", {"text": "before"}))
    emit(server, "a", ("turn_start", {"turn": "t1", "text": "hi"}), ("delta", {"turn": "t1", "text": "Hel"}))
    wait_until(lambda: core.busy and core.seq >= 3)
    attached = attach(server, "b", core.id)
    assert attached["busy"] is True
    _, events = stream(server, "b", since=attached["since"])
    assert [d["event"] for _, _, d in read_with_ids(events, 2)] == ["turn_start", "delta"]


def test_rewriting_the_conversation_tells_the_other_pages(server, scripted):
    core = start(server, "a")
    attach(server, "b", core.id)
    _, b_events = stream(server, "b")
    ask(server, "a", 3, "rewind", back=2)
    (_, _, data), = read_with_ids(b_events, 1)
    assert data == {"event": "session_updated", "data": {}}


def test_attaching_to_a_core_that_is_gone(server, scripted):
    _, res = request(server, "POST", "/api/attach?client=b", body=json.dumps({"core": "nope"}))
    assert res.status == 410


def test_a_new_core_starts_on_the_conversation_the_page_asks_for(tmp_path, monkeypatch):
    """A page that lost its core (a phone asleep, quark web restarted) or starts again (a reload,
    the Android app remade) asks for the conversation it had, instead of "default": opened later,
    the core would hold "default" meanwhile, which another device may have open, and that
    device's page would be taken to this one's conversation (or this one to "default")."""
    from quark import session as session_module

    monkeypatch.setattr(session_module, "SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "project"
    workspace.mkdir()
    directory = session_module.workspace_dir(workspace)
    directory.mkdir(parents=True)
    (directory / "chat-1.json").write_text('{"messages": []}')
    assert webui.start_session(str(workspace), "chat-1") == "chat-1"
    # Not saved: only as a new one nothing was written to yet.
    assert webui.start_session(str(workspace), "chat-2") is None
    assert webui.start_session(str(workspace), "chat-2", True) == "chat-2"
    # Nothing but a valid name, and only a real true for `fresh`.
    for bad in ("../x", "", None, 3, "a/b", "x.corrupt"):
        assert webui.start_session(str(workspace), bad, True) is None
    assert webui.start_session(str(workspace), "chat-2", "yes") is None
    options = json.loads(webui._forwarded_args(webui.argparse.Namespace(session="default"), str(workspace), "chat-1"))
    assert options["session"] == "chat-1" and options["command"] == "serve"
    options = json.loads(webui._forwarded_args(webui.argparse.Namespace(session="default"), str(workspace)))
    assert options["session"] == "default"


def test_start_passes_the_conversation_to_the_core(server, scripted, monkeypatch, tmp_path):
    seen = []
    real = webui.Core

    def recording(args, workspace, core_id="", session=None):
        seen.append(session)
        return real(args, workspace, core_id, session)

    monkeypatch.setattr(webui, "Core", recording)
    body = json.dumps({"session": "chat-9", "fresh": True})
    _, res = request(server, "POST", "/api/start?client=a", body=body)
    assert res.status == 204
    _, res = request(server, "POST", "/api/start?client=b", body=json.dumps({"session": "../etc", "fresh": True}))
    assert res.status == 204
    _, res = request(server, "POST", "/api/start?client=c", body="{}")
    assert res.status == 204
    assert seen == ["chat-9", None, None]


def test_a_page_that_left_without_a_word_stops_counting(server, scripted, monkeypatch):
    """A phone's browser closed by the system sends no beacon: its page stayed on the core for
    good, which then looked shared (so it refused to move to another conversation)."""
    core = start(server, "a")
    attach(server, "gone", core.id)
    conn, _ = stream(server, "a")
    wait_until(lambda: "a" in core.streaming)
    ask(server, "a", 1, "open_session", name="x")  # shared: refused
    assert len(core.clients) == 2
    server.cores._forget_gone_pages(time.monotonic())
    assert core.clients == {"a", "gone"}  # not yet: it may be a reload
    server.cores._forget_gone_pages(time.monotonic() + webui.ORPHAN_GRACE + 1)
    assert core.clients == {"a"} and server.cores.get("gone") is None
    # A page that's away from a core nobody else follows keeps it: it comes back to it.
    alone = start(server, "b")
    server.cores._forget_gone_pages(time.monotonic() + webui.ORPHAN_GRACE + 1)
    assert alone.clients == {"b"} and server.cores.get("b") is alone
    conn.close()


def test_a_late_first_stream_still_gets_ready(server, scripted):
    """The page that started a core gets, on its first stream, everything since the core
    started: a stream that connected after "ready" (Android's WebView while its screen was
    being remade) left the page on "Starting Quark…" for good."""
    core = start(server, "a")
    emit(server, "a", ("ready", {"session": "s1"}), ("status", {"busy": False}))
    wait_until(lambda: core.seq >= 2)
    _, res = stream(server, "a")
    seen = [data["event"] for _, _, data in read_with_ids(res, 2)]
    assert seen == ["ready", "status"]
    # Another page that follows it starts from now, as before.
    attach(server, "b", core.id)
    _, other = stream(server, "b")
    emit(server, "a", ("notice", {"text": "x"}))
    (_, _, data), = read_with_ids(other, 1)
    assert data["event"] == "notice"
