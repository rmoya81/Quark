"""Answering a permission: refuse and say what to do instead, and refusals after a while."""

from __future__ import annotations

from quark import config
from quark.message import ToolCall
from quark.providers.base import CompletionResult
from quark.tools.base import ToolRegistry, deny_with

from test_server import AskingTool, call, make_server


def danger(i):
    return CompletionResult(content="", tool_calls=[ToolCall(id=f"c{i}", name="danger", arguments={})])


def test_refusing_with_a_note_tells_the_model_what_to_do(tmp_path, monkeypatch):
    registry = ToolRegistry([AskingTool()])
    server, out, agent = make_server(tmp_path, monkeypatch, [danger(1), CompletionResult(content="ok")], tools=registry)
    call(server, out, "send", text="run it")
    request = out.wait_for("approval_request")[0]
    assert request["expires_in"] is None  # waits until answered, by default
    call(server, out, "approve", request_id=2, id=request["id"], approved=False, note="use pytest -x instead")
    out.wait_for("turn_end")
    (done,) = out.events("approval_done")
    assert done == {"id": request["id"], "approved": False, "note": "use pytest -x instead"}
    (end,) = out.events("tool_end")
    assert end["output"].startswith("Error: rejected") and "use pytest -x instead" in end["output"]
    tool_message = [m for m in agent.session.messages if m.role == "tool"][0]
    assert "use pytest -x instead" in tool_message.content  # what the model reads


def test_a_note_with_an_approval_is_ignored(tmp_path, monkeypatch):
    registry = ToolRegistry([AskingTool()])
    server, out, _ = make_server(tmp_path, monkeypatch, [danger(1), CompletionResult(content="ok")], tools=registry)
    call(server, out, "send", text="run it")
    request = out.wait_for("approval_request")[0]
    call(server, out, "approve", request_id=2, id=request["id"], approved=True, note="whatever")
    out.wait_for("turn_end")
    assert out.events("tool_end")[0]["output"] == "did it"


def test_an_unanswered_permission_can_be_refused_after_a_while(tmp_path, monkeypatch):
    monkeypatch.setenv("QUARK_APPROVAL_DENY_AFTER", "0.005")  # minutes: 0.3 s
    registry = ToolRegistry([AskingTool()])
    server, out, _ = make_server(tmp_path, monkeypatch, [danger(1), CompletionResult(content="ok")], tools=registry)
    call(server, out, "send", text="run it")
    request = out.wait_for("approval_request")[0]
    assert abs(request["expires_in"] - 0.3) < 1e-9
    out.wait_for("turn_end")
    (done,) = out.events("approval_done")
    assert done["approved"] is False and "Nobody answered" in done["note"]
    assert "Don't retry it" in out.events("tool_end")[0]["output"]


def test_deny_after_setting(monkeypatch):
    monkeypatch.delenv("QUARK_APPROVAL_DENY_AFTER", raising=False)
    monkeypatch.setattr(config, "load_saved_config", lambda: {"approval_deny_after": 15})
    assert config.approval_deny_after() == 900
    monkeypatch.setattr(config, "load_saved_config", lambda: {"approval_deny_after": "nope"})
    assert config.approval_deny_after() == 0
    monkeypatch.setattr(config, "load_saved_config", lambda: {})
    assert config.approval_deny_after() == 0


def test_a_note_left_by_another_call_doesnt_leak_into_the_next(tmp_path):
    registry = ToolRegistry([AskingTool()])
    deny_with("stale")
    assert "stale" not in registry.execute("danger", {})
