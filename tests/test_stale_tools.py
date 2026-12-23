"""Old "unknown tool" failures and the model's own refusals after them are taken out of what
the model reads once the tool is there again; the conversation file is left alone."""

from quark.agent import Agent
from quark.message import Message, ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.stale_tools import repair_history
from quark.tools import default_registry
from quark.tools.approval import approve_all


def _strata():
    return [
        Message(role="user", content="ejecuta date"),
        Message(role="assistant", content="", tool_calls=[ToolCall(id="a", name="run_shell", arguments={"command": "date"})]),
        Message(role="tool", content="Error: unknown tool 'run_shell'", tool_call_id="a", name="run_shell"),
        Message(role="assistant", content="", tool_calls=[ToolCall(id="b", name="request_tools", arguments={"topic": "shell"})]),
        Message(role="tool", content="Unknown topic 'shell'. Available: (none left)", tool_call_id="b", name="request_tools"),
        Message(role="assistant", content="No puedo ejecutarlo: run_shell está desactivado en esta sesión."),
        Message(role="user", content="ejecuta el comando sleep 5; date"),
    ]


def test_stale_failures_are_replaced_and_the_last_message_gets_a_note():
    messages = _strata()
    sent = repair_history(messages, {"read_file", "run_shell"}, {"shell": ["run_shell"]})
    assert "available now" in sent[2].content and "unknown tool" not in sent[2].content
    assert sent[4].content == "Unlocked: run_shell. They're available now."
    assert sent[6].content.startswith("[Note from Quark, not from the user: run_shell is available now.")
    assert sent[6].content.endswith("ejecuta el comando sleep 5; date")
    assert sent[5] is messages[5]  # the model's own words are left as they were
    assert messages[2].content == "Error: unknown tool 'run_shell'"  # the history itself is untouched


def test_a_refusal_alone_is_enough_for_the_note():
    messages = [
        Message(role="user", content="run ls"),
        Message(role="assistant", content="I can't run that: the shell is disabled in this session."),
        Message(role="user", content="run ls please"),
    ]
    sent = repair_history(messages, {"run_shell"})
    assert sent[2].content.startswith("[Note from Quark")


def test_nothing_changes_when_the_tool_is_still_missing_or_worked_since():
    messages = _strata()
    assert repair_history(messages, {"read_file"}) is messages  # still no shell: the errors are true
    worked = _strata()[:6] + [
        Message(role="user", content="try again"),
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c", name="run_shell", arguments={"command": "date"})]),
        Message(role="tool", content="Mon\n[exit code 0]", tool_call_id="c", name="run_shell"),
        Message(role="assistant", content="Mon"),
        Message(role="user", content="and now?"),
    ]
    sent = repair_history(worked, {"run_shell"}, {"shell": ["run_shell"]})
    assert "available now" in sent[2].content  # the old failure is still cleaned up
    assert not sent[-1].content.startswith("[Note")  # but no note: it has used the shell since
    clean = [Message(role="user", content="hola"), Message(role="assistant", content="hola"), Message(role="user", content="qué tal")]
    assert repair_history(clean, {"run_shell"}) is clean


class Recorder(Provider):
    name = "rec"

    def __init__(self, results):
        super().__init__(api_key="x", model="rec")
        self.results = list(results)
        self.sent = []

    def complete(self, messages, tools, system, on_delta=None):
        self.sent.append([m.content for m in messages])
        return self.results.pop(0)


def test_the_agent_sends_the_repaired_copy_and_saves_the_real_history(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "s")
    session = Session("strata")
    for message in _strata()[:-1]:
        session.append(message)
    provider = Recorder([CompletionResult(content="ok")])
    registry = default_registry(workspace=tmp_path, progressive=True, allow_shell=True, shell_confirm=approve_all)
    Agent(provider=provider, tools=registry, session=session).step("ejecuta el comando sleep 5; date")
    sent = provider.sent[0]
    assert "available now" in sent[2]
    assert sent[6].startswith("[Note from Quark") and "run_shell" in sent[6].split("]")[0]
    saved = Session("strata").messages
    assert saved[2].content == "Error: unknown tool 'run_shell'"
    assert saved[6].content == "ejecuta el comando sleep 5; date"


def test_two_doubted_tools_are_named_and_the_note_ends_once_a_tool_works():
    history = [
        Message(role="user", content="lee esta web"),
        Message(role="assistant", content="", tool_calls=[ToolCall(id="w", name="web_fetch", arguments={"url": "x"})]),
        Message(role="tool", content="Error: unknown tool 'web_fetch'", tool_call_id="w", name="web_fetch"),
        Message(role="assistant", content="No puedo leer webs."),
    ] + _strata()
    available = {"read_file", "run_shell", "web_fetch"}
    sent = repair_history(history, available, {"shell": ["run_shell"]})
    assert sent[-1].content.startswith("[Note from Quark, not from the user: run_shell, web_fetch are available now.")
    # run_shell works in that turn; web_fetch is never used again: no note on the next turn.
    later = history + [
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c", name="run_shell", arguments={"command": "date"})]),
        Message(role="tool", content="Mon\n[exit code 0]", tool_call_id="c", name="run_shell"),
        Message(role="assistant", content="Mon"),
        Message(role="user", content="gracias, ¿y ahora?"),
    ]
    sent = repair_history(later, available, {"shell": ["run_shell"]})
    assert sent[-1].content == "gracias, ¿y ahora?"
    assert "available now" in sent[6].content  # old failures are still cleaned up
    # A new refusal after that brings the note back, naming only what is in doubt.
    again = later + [
        Message(role="assistant", content="Lo siento, no tengo web_fetch disponible."),
        Message(role="user", content="lee la web"),
    ]
    assert repair_history(again, available)[-1].content.startswith("[Note from Quark, not from the user: web_fetch is available now.")
