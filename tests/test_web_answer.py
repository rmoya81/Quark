"""`quark web`: denying a permission from a phone notice (POST /api/answer), and the core and
approval a Web Push notice carries for it."""

from __future__ import annotations

import json

import pytest

from quark import webui
from tests.test_web_devices import pair_code, pair, phone_headers, phone_ready  # noqa: F401 - fixtures
from tests.test_web_shared import emit, scripted, start, wait_until  # noqa: F401
from tests.test_webui import request, server  # noqa: F401


def answered(core):
    """The approve requests the notice's client sent, as the scripted core echoed them back."""
    out = []
    for _, to, _, kind, data in list(core.log):
        if to == webui.NOTICE_CLIENT and kind == "line":
            result = json.loads(data).get("result") or {}
            if result.get("method") == "approve":
                out.append(result["params"])
    return out


def answer(srv, body, headers=None):
    _, res = request(srv, "POST", "/api/answer", body=json.dumps(body), headers=headers or {})
    return res


def test_deny_from_a_notice(server, scripted):
    core = start(server, "a")
    emit(server, "a", ("approval_request", {"id": "x1", "question": "Run?"}))
    wait_until(lambda: "x1" in core._approvals)
    res = answer(server, {"core": core.id, "approval": "x1", "approved": False, "note": " use pytest -x "})
    assert res.status == 200 and json.loads(res.read()) == {"denied": True}
    wait_until(lambda: answered(core))
    assert answered(core) == [{"id": "x1", "approved": False, "note": "use pytest -x"}]


def test_only_denying_and_only_a_waiting_permission(server, scripted):
    core = start(server, "a")
    emit(server, "a", ("approval_request", {"id": "x1"}))
    wait_until(lambda: "x1" in core._approvals)
    assert answer(server, {"core": core.id, "approval": "x1", "approved": True}).status == 400
    assert answer(server, {"core": core.id, "approval": "x1"}).status == 400
    assert answer(server, {"core": core.id, "approval": "nope", "approved": False}).status == 409
    assert answer(server, {"core": "gone", "approval": "x1", "approved": False}).status == 410
    assert answer(server, {"approval": "x1", "approved": False}).status == 400
    emit(server, "a", ("approval_done", {"id": "x1", "approved": True}))
    wait_until(lambda: not core._approvals)
    assert answer(server, {"core": core.id, "approval": "x1", "approved": False}).status == 409
    assert answered(core) == []


def test_answer_needs_a_credential(phone_ready, scripted):
    core = start(phone_ready, "a")
    emit(phone_ready, "a", ("approval_request", {"id": "x1"}))
    wait_until(lambda: "x1" in core._approvals)
    _, res = request(phone_ready, "POST", "/api/answer", cookie=False, headers=phone_headers(phone_ready),
                     body=json.dumps({"core": core.id, "approval": "x1", "approved": False}))
    assert res.status == 401
    res = pair(phone_ready, pair_code(phone_ready), key=True)
    key = json.loads(res.read())["key"]
    _, res = request(phone_ready, "POST", "/api/answer", cookie=False, headers=phone_headers(phone_ready, key, bearer=True),
                     body=json.dumps({"core": core.id, "approval": "x1", "approved": False}))
    assert res.status == 200


def test_the_newest_waiting_permission_is_remembered(server, scripted):
    core = start(server, "a")
    emit(server, "a", ("approval_request", {"id": "1"}), ("approval_request", {"id": "2"}))
    wait_until(lambda: core.last_approval == "2")
    _, res = request(server, "GET", "/api/cores")
    assert [c["waiting"] for c in json.loads(res.read())["cores"]] == ["2"]
    emit(server, "a", ("approval_done", {"id": "2"}))
    wait_until(lambda: core.last_approval == "1")
    emit(server, "a", ("approval_done", {"id": "1"}))
    wait_until(lambda: core.last_approval is None)


class Push:
    def __init__(self):
        self.sent = []

    def send(self, notice, alive):
        self.sent.append(notice)


@pytest.mark.parametrize("kind, carries", [("approval", True), ("done", False)])
def test_a_web_push_notice_carries_what_deny_needs(server, scripted, monkeypatch, kind, carries):
    core = start(server, "a")
    emit(server, "a", ("approval_request", {"id": "x9"}))
    wait_until(lambda: core.last_approval == "x9")
    push = Push()
    notifier = webui.Notifier(None, None, lambda c: None, push, lambda c: "/")
    monkeypatch.setattr(webui.threading, "Thread", lambda target, args, daemon: type("T", (), {"start": lambda self: target(*args)})())
    notifier.tell(core, kind)
    (notice,) = push.sent
    if carries:
        assert notice["core"] == core.id and notice["approval"] == "x9"
    else:
        assert "core" not in notice and "approval" not in notice
