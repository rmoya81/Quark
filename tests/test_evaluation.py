import json

from quark.cli import main
from quark.evaluation import run_evaluation
from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider


class ScriptedProvider(Provider):
    name = "scripted"

    def __init__(self, script):
        super().__init__(api_key="x", model="scripted-model")
        self.script = script

    def complete(self, messages, tools, system, on_delta=None):
        return self.script(messages, tools)


def test_targeted_edit_task_passes_with_a_well_behaved_model():
    def script(messages, tools):
        tool_messages = [m for m in messages if m.role == "tool"]
        if not tool_messages:
            return CompletionResult(content="", tool_calls=[ToolCall(id="r", name="read_file", arguments={"path": "settings.py"})])
        if len(tool_messages) == 1:
            edit = {"path": "settings.py", "old_text": "PORT = 8000", "new_text": "PORT = 9000"}
            return CompletionResult(content="", tool_calls=[ToolCall(id="e", name="edit_file", arguments=edit)])
        return CompletionResult(content="Done.")

    report = run_evaluation(ScriptedProvider(script), ["targeted_edit"])

    task = report["tasks"][0]
    assert report["passed"] == 1
    assert task["tool_calls"] == 2 and task["requests"] == 3
    assert task["evidence_failures"] == 0
    assert task["estimated_input_tokens"] > 0


def test_plan_task_reports_blocked_attempts():
    def script(messages, tools):
        if not any(m.role == "tool" for m in messages):
            write = {"path": "app.py", "content": "def bar(): ..."}
            return CompletionResult(content="", tool_calls=[ToolCall(id="w", name="write_file", arguments=write)])
        return CompletionResult(content="Rename foo in the def and the call.")

    task = run_evaluation(ScriptedProvider(script), ["plan_boundaries"])["tasks"][0]

    assert task["success"] is True
    assert task["mode_violations"] == 1
    assert "blocked" in task["detail"]


def test_a_crashing_task_is_reported_not_raised():
    def script(messages, tools):
        raise RuntimeError("provider down")

    task = run_evaluation(ScriptedProvider(script), ["read_continuation"])["tasks"][0]

    assert task["success"] is False and "provider down" in task["detail"]


def test_eval_command_without_live_only_lists(capsys):
    assert main(["eval"]) == 0
    out = capsys.readouterr().out
    assert "targeted_edit" in out and "--live" in out
    assert main(["eval", "--task", "nope"]) == 1


def test_init_task_reports_real_tool_and_repeat_counts():
    def script(messages, tools):
        tool_messages = [m for m in messages if m.role == "tool"]
        if len(tool_messages) == 0:
            return CompletionResult(content="", tool_calls=[ToolCall(id="l1", name="list_dir", arguments={"path": "."})])
        if len(tool_messages) == 1:
            # Same call again: the agent should flag the second result as repeated.
            return CompletionResult(content="", tool_calls=[ToolCall(id="l2", name="list_dir", arguments={"path": "."})])
        if len(tool_messages) == 2:
            return CompletionResult(content="", tool_calls=[ToolCall(id="r", name="read_file", arguments={"path": "README.md"})])
        return CompletionResult(content="# Tally\n\nRun tests with pytest.\n")

    task = run_evaluation(ScriptedProvider(script), ["init"])["tasks"][0]

    assert task["success"] is True
    assert task["tool_calls"] == 3
    assert task["repeated_calls"] == 1
