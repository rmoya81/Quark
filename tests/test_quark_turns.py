"""Turns Quark writes in the user's place (the nudge after a reply spent on reasoning, Momentum's
reminders, a Stop hook's reason): the model sees them, people don't."""

import json

from quark.agent import Agent
from quark.checkpoints import undo_back
from quark.export import export_markdown
from quark.export_html import export_html
from quark.message import OVERTHINKING_NUDGE, TRUNCATED_TEXT, Message, said_by_user, written_by_quark
from quark.providers.base import CompletionResult
from quark.session import Session, first_words
from quark.tools.base import ToolRegistry

from test_agent import FakeProvider, make_session
from test_server import call, make_server


def _nudged(tmp_path, monkeypatch, first="hola"):
    rounds = [CompletionResult(content="", stop_reason="length"), CompletionResult(content="Hecho.")]
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(provider=FakeProvider(rounds), tools=ToolRegistry(), session=session)
    agent.step(first)
    assert [m.content for m in session.messages if m.role == "user"] == [first, OVERTHINKING_NUDGE]
    return agent


def test_what_quark_writes_is_told_apart_also_in_old_conversations():
    assert written_by_quark("user", OVERTHINKING_NUDGE)
    assert written_by_quark("user", "[Momentum] Not finished: requirements R2 have no proof.")
    assert written_by_quark("user", "[Stop hook] the tests still fail")
    assert not written_by_quark("user", "hola")
    assert not written_by_quark("assistant", OVERTHINKING_NUDGE)
    assert said_by_user({"role": "user", "content": "arregla el login"})
    assert not said_by_user(Message(role="user", content=OVERTHINKING_NUDGE))


def test_the_nudge_never_names_the_conversation(tmp_path, monkeypatch):
    agent = _nudged(tmp_path, monkeypatch)
    saved = json.loads(agent.session.path.read_text(encoding="utf-8"))["messages"]
    assert first_words(saved) == "hola"


def test_the_web_history_leaves_it_out_and_counts_only_people_s_messages(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [])
    agent.session.messages[:] = [
        Message(role="user", content="arregla el login"),
        Message(role="assistant", content=""),
        Message(role="user", content=OVERTHINKING_NUDGE),
        Message(role="assistant", content="Hecho."),
        Message(role="user", content="[Momentum] Not finished: requirements R1 have no proof."),
        Message(role="assistant", content="Probado."),
    ]
    agent.session.messages[1].content = TRUNCATED_TEXT  # saved like this when Quark asked it to act
    history = call(server, out, "history")["result"]["messages"]
    assert [m["content"] for m in history if m["role"] == "user"] == ["arregla el login"]
    assert "truncated" not in json.dumps(history)
    # "Edit this message" counts the messages the page shows: the 1st from the end is the person's.
    result = call(server, out, "edit_from", request_id=2, ordinal=1)["result"]
    assert result["text"] == "arregla el login"
    assert agent.session.messages == []


def test_exports_undo_and_the_full_screen_skip_it(tmp_path, monkeypatch):
    agent = _nudged(tmp_path, monkeypatch, first="arregla el login")
    assert OVERTHINKING_NUDGE not in export_markdown(agent.session)
    assert "whole output budget" not in export_html(agent.session)
    assert "truncated" not in export_markdown(agent.session)
    assert undo_back(agent.session) == len(agent.session.messages)  # back to the person's message


async def test_the_full_screen_history_skips_it(tmp_path, monkeypatch):
    from quark.tui import QuarkTUI

    agent = _nudged(tmp_path, monkeypatch, first="arregla el login")
    app = QuarkTUI(agent=agent, provider_label="fake/fake")
    async with app.run_test() as pilot:
        await pilot.pause()
        shown = " ".join(str(b.render()) for b in app.query(".bubble.user .content"))
        assert "arregla el login" in shown and "whole output budget" not in shown
