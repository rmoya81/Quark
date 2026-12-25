"""Momentum mode: Quark holds the model to its own criteria and checks the work itself."""

import json

from quark import momentum
from quark.agent import MODES, Agent
from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.tools.base import Tool, ToolRegistry

M = momentum.MODE


class ScriptedProvider(Provider):
    """Replies from a list; records the system prompt and tool names of each request."""

    name = "fake"

    def __init__(self, responses):
        super().__init__(api_key="fake", model="fake")
        self._responses = list(responses)
        self.systems: list[str] = []
        self.tools_seen: list[list[str]] = []
        self.last_messages: list[list[str]] = []  # contents of the messages sent, per request

    def complete(self, messages, tools, system, on_delta=None):
        self.systems.append(system)
        self.last_messages.append([m.content for m in messages])
        self.tools_seen.append([t.name for t in tools])
        result = self._responses.pop(0) if self._responses else CompletionResult(content="(out of script)")
        if on_delta and result.content:
            on_delta(result.content)
        return result


class FakeShell(Tool):
    """run_shell stand-in: answers from a list of outputs, or refuses like a denied approval."""

    name = "run_shell"
    description = "shell"
    parameters = {"type": "object", "properties": {"command": {"type": "string"}}}

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.commands: list[str] = []

    def run(self, command: str) -> str:
        self.commands.append(command)
        return self.outputs.pop(0) if self.outputs else "ok\n[exit code 0]"


class WriteTool(Tool):
    name = "write_file"
    description = "write"
    parameters = {"type": "object", "properties": {"path": {"type": "string"}}}

    def __init__(self):
        self.calls = 0

    def run(self, path: str = "") -> str:
        self.calls += 1
        return f"Wrote {path}"


def call(name, n, **arguments):
    return CompletionResult(content="", tool_calls=[ToolCall(id=f"c{n}", name=name, arguments=arguments)])


def text(content):
    return CompletionResult(content=content)


def make(tmp_path, monkeypatch, responses, tools=(), mode=M):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    provider = ScriptedProvider(responses)
    agent = Agent(provider=provider, tools=ToolRegistry(list(tools)), session=Session("m"), mode=mode)
    agent.momentum_limits = momentum.Limits(steps=40, minutes=None, cost=None)
    return agent, provider


def user_texts(agent):
    return [m.content for m in agent.session.messages if m.role == "user"]


def test_mode_cycles_build_plan_momentum(tmp_path, monkeypatch):
    agent, _ = make(tmp_path, monkeypatch, [], mode="build")
    assert MODES == ("build", "plan", M)
    assert [agent.toggle_mode() for _ in range(3)] == ["plan", M, "build"]


def test_goal_tool_only_offered_in_momentum(tmp_path, monkeypatch):
    agent, provider = make(tmp_path, monkeypatch, [text("hi"), text("hi")])
    agent.step("hello")
    assert momentum.TOOL in provider.tools_seen[-1]
    assert momentum.PROMPT in provider.systems[-1]
    agent.mode = "build"
    agent.step("hello")
    assert momentum.TOOL not in provider.tools_seen[-1]
    assert momentum.PROMPT not in provider.systems[-1]


def test_a_plain_question_ends_at_once(tmp_path, monkeypatch):
    agent, provider = make(tmp_path, monkeypatch, [text("Paris.")])
    reply = agent.step("capital of France?")
    assert reply.startswith("Paris.")
    assert f"— {momentum.NAME}:" in reply
    assert len(provider.systems) == 1


def test_open_criteria_send_the_model_back_to_work(tmp_path, monkeypatch):
    write = WriteTool()
    agent, provider = make(
        tmp_path,
        monkeypatch,
        [
            call("goal", 1, criteria=["a.py exists", "b.py exists"]),
            call("write_file", 2, path="a.py"),
            call("goal", 3, done=[1]),
            text("I wrote a.py, shall I go on?"),  # stops early: criterion 2 open
            call("write_file", 4, path="b.py"),
            call("goal", 5, done=[2]),
            text("Both done."),
        ],
        tools=[write],
    )
    reply = agent.step("make a.py and b.py")
    assert write.calls == 2
    assert reply.startswith("Both done.")
    assert "2/2 criteria met" in reply
    nudges = [t for t in user_texts(agent) if t.startswith(f"[{momentum.NAME}] Not finished")]
    assert len(nudges) == 1 and "criteria 2" in nudges[0]


def test_the_goal_is_in_every_request_and_survives_compaction(tmp_path, monkeypatch):
    agent, provider = make(
        tmp_path, monkeypatch, [call("goal", 1, criteria=["tests pass"], check="pytest -q"), text("blocked?")]
    )
    agent.momentum_limits.steps = 2
    agent.step("fix the tests")
    assert any("1. [ ] tests pass" in m for m in provider.last_messages[-1])
    # The goal lives beside the session, not in its messages: dropping every message keeps it.
    agent.session.messages = []
    agent.session.save()
    again = Agent(provider=provider, tools=ToolRegistry(), session=Session("m"), mode=M)
    again.momentum_limits = momentum.Limits(steps=5, minutes=None)
    provider._responses = [text("ok")]
    again.step("continue")
    # Compaction (here: every message gone) dropped it from the conversation; it comes back
    # from the goal file as a note, once.
    sent = provider.last_messages[-1]
    notes = [m for m in sent if m.startswith(f"[{momentum.NAME}] Current")]
    assert len(notes) == 1
    assert "1. [ ] tests pass" in notes[0] and "check: pytest -q" in notes[0]


def test_the_system_prompt_stays_the_same_while_the_goal_changes(tmp_path, monkeypatch):
    # The goal changes every few steps; in the system prompt that made the server re-read the
    # whole history each time instead of reusing its prompt cache.
    write = WriteTool()
    agent, provider = make(
        tmp_path,
        monkeypatch,
        [
            call("goal", 1, criteria=["a.py exists"]),
            call("write_file", 2, path="a.py"),
            call("goal", 3, done=[1]),
            text("Done."),
        ],
        tools=[write],
    )
    agent.step("make a.py")
    assert len(set(provider.systems)) == 1
    # Requests only grow at the end: each one starts with all of the previous one, which is
    # what a server's prompt cache can reuse (Ollama re-read everything otherwise).
    sent = provider.last_messages
    for before, after in zip(sent, sent[1:]):
        assert after[: len(before)] == before


def test_a_goal_from_an_earlier_turn_is_shown_once_and_kept(tmp_path, monkeypatch):
    write = WriteTool()
    agent, provider = make(
        tmp_path,
        monkeypatch,
        [
            call("goal", 1, criteria=["a.py exists", "b.py exists"]),
            call("write_file", 2, path="a.py"),
            call("goal", 3, done=[1]),
            text("a.py done, b.py next time."),
        ],
        tools=[write],
    )
    agent.momentum_limits.steps = 4
    agent.step("make a.py and b.py")
    provider._responses = [call("write_file", 4, path="b.py"), call("goal", 5, done=[2]), text("Both done.")]
    agent.momentum_limits.steps = 40
    agent.step("go on")
    sent = provider.last_messages
    first_of_turn = next(i for i, msgs in enumerate(sent) if "go on" in msgs)
    for before, after in zip(sent[first_of_turn:], sent[first_of_turn + 1 :]):
        assert after[: len(before)] == before
    notes = [m for m in sent[-1] if m.startswith(f"[{momentum.NAME}] Current")]
    assert len(notes) <= 1


def test_quark_runs_the_check_and_hands_back_a_failure(tmp_path, monkeypatch):
    shell = FakeShell(["FAILED test_x\n[exit code 1]", "1 passed\n[exit code 0]"])
    write = WriteTool()
    agent, _ = make(
        tmp_path,
        monkeypatch,
        [
            call("goal", 1, criteria=["tests pass"], check="pytest -q"),
            call("write_file", 2, path="x.py"),
            call("goal", 3, done=[1]),
            text("Done."),  # Quark runs the check: it fails
            call("write_file", 4, path="x.py"),
            text("Fixed."),  # Quark runs the check again: it passes
        ],
        tools=[shell, write],
    )
    reply = agent.step("fix it")
    assert shell.commands == ["pytest -q", "pytest -q"]
    assert any("it failed" in t and "FAILED test_x" in t for t in user_texts(agent))
    assert reply.startswith("Fixed.")
    assert "check `pytest -q` passed" in reply


def test_check_not_rerun_when_nothing_changed_since_it_passed(tmp_path, monkeypatch):
    shell = FakeShell(["ok\n[exit code 0]"])
    agent, _ = make(
        tmp_path,
        monkeypatch,
        [
            call("goal", 1, criteria=["works"], check="make test"),
            call("run_shell", 2, command="make test"),
            call("goal", 3, done=[1]),
            text("Done."),
        ],
        tools=[shell],
    )
    reply = agent.step("go")
    # The model ran the check itself and nothing changed after: its result counts, Quark doesn't repeat it.
    assert shell.commands == ["make test"]
    assert "check `make test` passed" in reply


def test_a_failed_check_is_not_rerun_until_something_changes(tmp_path, monkeypatch):
    shell = FakeShell(["FAILED\n[exit code 1]", "ok\n[exit code 0]"])
    write = WriteTool()
    agent, _ = make(
        tmp_path,
        monkeypatch,
        [
            call("goal", 1, criteria=["works"], check="make test"),
            call("write_file", 9, path="x"),
            call("goal", 2, done=[1]),
            text("Done."),  # Quark runs the check: fails
            text("I will now fix it."),  # only words: no rerun, a nudge instead
            call("write_file", 3, path="x"),
            text("Fixed."),  # something changed: Quark runs it again, it passes
        ],
        tools=[shell, write],
    )
    reply = agent.step("go")
    assert shell.commands == ["make test", "make test"]
    assert any("nothing has changed since" in t for t in user_texts(agent))
    assert "check `make test` passed" in reply


def test_a_shell_command_counts_as_a_change_for_the_check(tmp_path, monkeypatch):
    shell = FakeShell(["ok\n[exit code 0]", "", "ok\n[exit code 0]"])
    agent, _ = make(
        tmp_path,
        monkeypatch,
        [
            call("goal", 1, criteria=["works"], check="make test"),
            call("run_shell", 2, command="make test"),
            call("run_shell", 3, command="sed -i s/a/b/ x.py"),
            call("goal", 4, done=[1]),
            text("Done."),
        ],
        tools=[shell],
    )
    agent.step("go")
    assert shell.commands == ["make test", "sed -i s/a/b/ x.py", "make test"]


def test_a_refused_call_is_never_retried_in_the_same_task(tmp_path, monkeypatch):
    shell = FakeShell(["Error: command rejected by user: rm -rf build"])
    agent, _ = make(
        tmp_path,
        monkeypatch,
        [
            call("goal", 1, criteria=["build dir clean"]),
            call("run_shell", 2, command="rm -rf build"),
            call("run_shell", 3, command="rm -rf build"),  # tries again: Quark answers itself
            call("goal", 4, blocked="the user refused deleting build/"),
            text("Blocked: I may not delete build/."),
        ],
        tools=[shell],
    )
    reply = agent.step("clean the build")
    assert shell.commands == ["rm -rf build"]  # asked once only
    tool_outputs = [m.content for m in agent.session.messages if m.role == "tool"]
    assert momentum.ALREADY_REFUSED in tool_outputs
    assert "blocked" in reply
    goal = momentum.GoalStore(agent.session).load()
    assert goal.refused and goal.refused[0].startswith("run_shell")


def test_deny_rule_refusals_count_too():
    assert momentum.refused("Error: refused by the permission rule `rm *` (deny). Don't retry it")
    assert momentum.refused("Error: the user rejected writing a.py")
    assert not momentum.refused("Error: command timed out after 120s")


def test_stopping_early_three_times_without_progress_ends_the_turn(tmp_path, monkeypatch):
    agent, _ = make(
        tmp_path,
        monkeypatch,
        [call("goal", 1, criteria=["x"]), text("a"), text("b"), text("c"), text("d")],
    )
    reply = agent.step("do x")
    assert reply.startswith("d")
    assert "stopped: criteria 1 still open" in reply


def test_a_loop_gets_one_nudge_then_stops(tmp_path, monkeypatch):
    shell = FakeShell(["same\n[exit code 1]"] * 20)
    responses = [call("goal", 0, criteria=["x"])] + [call("run_shell", n, command="make") for n in range(1, 20)]
    agent, _ = make(tmp_path, monkeypatch, responses, tools=[shell])
    reply = agent.step("do x")
    assert momentum.REASSESS in user_texts(agent)
    assert "no progress" in reply.lower()
    assert len(shell.commands) < 15


def test_step_limit_ends_the_turn_with_a_report(tmp_path, monkeypatch):
    write = WriteTool()
    responses = [call("goal", 0, criteria=["x"])] + [call("write_file", n, path=f"{n}.py") for n in range(1, 30)]
    agent, _ = make(tmp_path, monkeypatch, responses, tools=[write])
    agent.momentum_limits = momentum.Limits(steps=5, minutes=None)
    reply = agent.step("do x")
    assert "step limit (5)" in reply
    assert write.calls == 4


def test_cost_limit(tmp_path, monkeypatch):
    agent, _ = make(tmp_path, monkeypatch, [call("goal", 0, criteria=["x"])] + [text("t")] * 5)
    costs = iter([0.0, 0.5, 2.0, 2.0, 2.0, 2.0])
    monkeypatch.setattr(agent, "session_cost", lambda: next(costs))
    agent.momentum_limits = momentum.Limits(steps=50, minutes=None, cost=1.0)
    reply = agent.step("do x")
    assert "cost limit ($1)" in reply


def test_stop_ends_at_once(tmp_path, monkeypatch):
    import threading

    cancel = threading.Event()
    agent, provider = make(tmp_path, monkeypatch, [call("goal", 1, criteria=["x"]), text("a")])
    real = provider.complete

    def complete(*args, **kwargs):
        result = real(*args, **kwargs)
        cancel.set()  # the user presses Stop during the first request
        return result

    provider.complete = complete
    reply = agent.step("do x", cancel=cancel)
    assert "[stopped by the user]" in reply
    assert len(provider.systems) == 1


def test_files_changed_without_criteria_get_one_reminder(tmp_path, monkeypatch):
    write = WriteTool()
    agent, _ = make(
        tmp_path, monkeypatch, [call("write_file", 1, path="a"), text("done"), text("really done")], tools=[write]
    )
    reply = agent.step("write a")
    assert reply.startswith("really done")
    assert sum("wrote no criteria" in t for t in user_texts(agent)) == 1


def test_a_finished_goal_is_cleared_by_the_next_request(tmp_path, monkeypatch):
    agent, provider = make(
        tmp_path, monkeypatch, [call("goal", 1, criteria=["x"]), call("goal", 2, done=[1]), text("ok"), text("hi")]
    )
    agent.step("do x")
    assert momentum.GoalStore(agent.session).load().finished
    agent.step("something else")
    assert momentum.GoalStore(agent.session).load() is None
    assert "1. [x] x" not in provider.systems[-1]


def test_limits_resolve_flags_over_config_over_defaults():
    assert momentum.Limits.resolve({}) == momentum.Limits()
    saved = {M: {"steps": 10, "minutes": 5, "cost": 0.5}}
    assert momentum.Limits.resolve(saved) == momentum.Limits(10, 5.0, 0.5)
    assert momentum.Limits.resolve(saved, steps=3, minutes=0) == momentum.Limits(3, None, 0.5)


def test_goal_file_sits_beside_the_session(tmp_path, monkeypatch):
    agent, _ = make(tmp_path, monkeypatch, [call("goal", 1, criteria=["x"], note="tried A"), text("a")] + [text("b")] * 4)
    agent.step("go")
    data = json.loads((tmp_path / ".m.goal.json").read_text())
    assert data["criteria"] == ["x"] and data["notes"] == ["tried A"]


def test_restating_the_same_criteria_is_not_progress(tmp_path, monkeypatch):
    agent, _ = make(tmp_path, monkeypatch, [])
    tool = momentum.GoalTool(momentum.GoalStore(agent.session))
    tool.run(criteria=["a", "b"], note="first")
    assert tool.touched
    tool.touched = False
    tool.run(criteria=["a", "b"], note="first")
    assert not tool.touched
    assert momentum.GoalStore(agent.session).load().notes == ["first"]
    tool.run(done=[1])
    assert tool.touched


def test_server_accepts_momentum_and_lists_the_modes(tmp_path, monkeypatch):
    from test_server import call, make_server

    server, out, agent = make_server(tmp_path, monkeypatch, [])
    assert call(server, out, "set_mode", mode=M)["result"]["mode"] == M
    assert agent.mode == M
    assert server.info()["modes"] == [{"id": "build", "name": "Build"}, {"id": "plan", "name": "Plan"}, {"id": M, "name": momentum.NAME}]


def test_telegram_momentum_command(tmp_path, monkeypatch):
    from test_telegram import make_bridge, run_until

    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [])
    api.push_text(f"/{M}")
    run_until(bridge, api, lambda: agent.mode == M and any(momentum.EMOJI in t for t in api.sent()))
    bridge._prepare_bot()
    menu = next(p for m, p in api.calls if m == "setMyCommands")["commands"]
    assert any(c["command"] == M and momentum.NAME in c["description"] for c in menu)


def test_the_time_limit_holds_in_the_middle_of_a_long_reply(tmp_path, monkeypatch):
    import time as _time

    agent, provider = make(tmp_path, monkeypatch, [call("goal", 1, criteria=["x"])])
    real = provider.complete

    def complete(messages, tools, system, on_delta=None):
        if len(provider.systems) >= 1:
            for _ in range(200):  # a runaway answer: streams for far longer than the limit
                _time.sleep(0.02)
                on_delta("blah ")
        return real(messages, tools, system, on_delta)

    provider.complete = complete
    agent.momentum_limits = momentum.Limits(steps=50, minutes=0.5 / 60)
    started = _time.monotonic()
    reply = agent.step("do x")
    assert _time.monotonic() - started < 2.5
    assert "time limit" in reply and "middle of a reply" in reply


def test_criteria_met_with_no_file_changed_is_not_done(tmp_path, monkeypatch):
    class FailingWrite(WriteTool):
        def run(self, path=""):
            return f"Error: read {path} with read_file before changing it"

    shell = FakeShell(["1 passed\n[exit code 0]"])
    write = WriteTool()
    agent, _ = make(
        tmp_path,
        monkeypatch,
        [
            call("goal", 1, criteria=["slug handles punctuation"], check="pytest -q"),
            call("edit_file", 2, path="slug.py"),  # fails: not read first
            call("goal", 3, done=[1]),
            text("Done."),  # nothing changed: Quark doesn't take it
            call("write_file", 4, path="slug.py"),
            text("Done now."),
        ],
        tools=[shell, write, type("E", (FailingWrite,), {"name": "edit_file"})()],
    )
    reply = agent.step("fix slugify")
    assert any("no file has been changed" in t for t in user_texts(agent))
    assert shell.commands == ["pytest -q"]  # the check ran only after a real change
    assert "check `pytest -q` passed" in reply


def test_files_changed_with_run_shell_count_as_changes(tmp_path, monkeypatch):
    # A model that edits with sed or a script (as the benchmark's scripted model does) did
    # change files: Quark must not send it back three times saying nothing changed.
    workspace = tmp_path / "project"
    workspace.mkdir()
    (workspace / "slug.py").write_text("old\n")

    class EditingShell(FakeShell):
        def run(self, command):
            if command.startswith("sed"):
                (workspace / "slug.py").write_text("new, longer\n")
                self.commands.append(command)
                return "[exit code 0]"
            return super().run(command)

    shell = EditingShell(["1 passed\n[exit code 0]"])
    agent, provider = make(
        tmp_path,
        monkeypatch,
        [
            call("goal", 1, criteria=["slug handles punctuation"], check="pytest -q"),
            call("run_shell", 2, command="sed -i s/old/new/ slug.py"),
            call("goal", 3, done=[1]),
            text("Done."),
        ],
        tools=[shell, WriteTool()],
    )
    agent.workspace = workspace
    reply = agent.step("fix slugify")
    assert not any("no file has been changed" in t for t in user_texts(agent))
    assert shell.commands == ["sed -i s/old/new/ slug.py", "pytest -q"]
    assert "check `pytest -q` passed" in reply


def test_fixing_files_from_the_shell_is_progress(tmp_path, monkeypatch):
    # Seen with glm-5.3-flash: a model editing its tests with `python - <<EOF` scripts, step
    # after step, was stopped as "no progress" though every step changed a file.
    workspace = tmp_path / "project"
    workspace.mkdir()
    target = workspace / "tests.py"
    target.write_text("v0\n")

    class EditingShell(FakeShell):
        def run(self, command):
            self.commands.append(command)
            if command.startswith("python - "):
                target.write_text(target.read_text() + "x\n")
            return "3 failed\n[exit code 1]"

    shell = EditingShell([])
    responses = [call("goal", 0, criteria=["tests pass"], check="pytest -q")]
    for n in range(1, 13):
        responses.append(call("run_shell", 2 * n, command=f"python - <<'EOF'  # fix {n}"))
        responses.append(call("run_shell", 2 * n + 1, command="pytest -q -x"))
    responses += [call("goal", 40, done=[1]), text("Done.")]
    agent, _ = make(tmp_path, monkeypatch, responses, tools=[shell, WriteTool()])
    agent.workspace = workspace
    reply = agent.step("make the tests pass")
    assert momentum.REASSESS not in user_texts(agent)
    assert "no progress" not in reply.lower()
    assert sum(c.startswith("python - ") for c in shell.commands) == 12


def test_a_cut_off_reply_does_not_end_the_task(tmp_path, monkeypatch):
    # Even when the reply has text and the overthinking retries are spent, criteria still open
    # mean the work goes on (seen: 0/5 criteria met, check not run, turn over).
    long_text = "I'll explain the plan in detail. " * 400
    write = WriteTool()
    agent, _ = make(
        tmp_path,
        monkeypatch,
        [
            call("goal", 1, criteria=["a.py exists"]),
            CompletionResult(content=long_text, stop_reason="length", usage={"input": 10, "output": 3000}),
            call("write_file", 2, path="a.py"),
            call("goal", 3, done=[1]),
            text("Done."),
        ],
        tools=[write],
    )
    reply = agent.step("make a.py")
    assert write.calls == 1
    assert "1/1 criteria met" in reply


def test_workspace_fingerprint(tmp_path):
    (tmp_path / "a.py").write_text("x")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "index").write_text("ignored")
    before = momentum.workspace_fingerprint(tmp_path)
    assert list(before) == [str(tmp_path / "a.py")]
    (tmp_path / ".git" / "index").write_text("still ignored")
    assert momentum.workspace_fingerprint(tmp_path) == before
    (tmp_path / "b.py").write_text("y")
    assert momentum.workspace_fingerprint(tmp_path) != before
    assert momentum.workspace_fingerprint(None) is None


def test_giving_up_after_failed_edits_without_criteria_gets_one_reminder(tmp_path, monkeypatch):
    class FailingEdit(Tool):
        name = "edit_file"
        description = "edit"
        parameters = {"type": "object", "properties": {"path": {"type": "string"}}}

        def run(self, path=""):
            return f"Error: read {path} with read_file before changing it"

    agent, provider = make(
        tmp_path,
        monkeypatch,
        [call("edit_file", 1, path="words.py"), text("I need to make smaller calls."), text("It is a question after all.")],
        tools=[FailingEdit()],
    )
    reply = agent.step("fix word_counts")
    assert sum("nothing has changed yet" in t for t in user_texts(agent)) == 1
    assert reply.startswith("It is a question after all.")


def test_reading_to_answer_a_question_needs_no_criteria(tmp_path, monkeypatch):
    class Read(Tool):
        name = "read_file"
        description = "read"
        parameters = {"type": "object", "properties": {"path": {"type": "string"}}}

        def run(self, path=""):
            return "def f(): pass"

    agent, provider = make(tmp_path, monkeypatch, [call("read_file", 1, path="a.py"), text("f does nothing.")], tools=[Read()])
    assert agent.step("what does f do?").startswith("f does nothing.")
    assert len(provider.systems) == 2


def test_a_blocker_without_any_refusal_is_questioned_once(tmp_path, monkeypatch):
    write = WriteTool()
    agent, _ = make(
        tmp_path,
        monkeypatch,
        [
            call("goal", 1, criteria=["x fixed"]),
            call("goal", 2, blocked="old_text not found"),
            text("I'm blocked."),
            call("write_file", 3, path="x"),
            call("goal", 4, done=[1]),
            text("Fixed after all."),
        ],
        tools=[write],
    )
    reply = agent.step("fix x")
    assert any("nothing was refused" in t for t in user_texts(agent))
    assert reply.startswith("Fixed after all.")
    # Asked once only: a second blocker ends the turn.
    agent2, _ = make(
        tmp_path / "b",
        monkeypatch,
        [call("goal", 1, criteria=["x"]), call("goal", 2, blocked="need the API key"), text("blocked"),
         call("goal", 3, blocked="need the API key"), text("still blocked: I need the API key")],
    )
    assert agent2.step("go").startswith("still blocked")


def test_the_goal_follows_a_rename_and_goes_with_clear(tmp_path, monkeypatch):
    # The goal lives beside the conversation as .NAME.goal.json: renaming it used to leave the
    # goal behind (lost), and /clear kept it, so the next conversation got the old criteria.
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    session = Session("tarea")
    session.save()
    momentum.GoalStore(session).save(momentum.Goal(request="fix login", criteria=["tests pass"]))
    session.rename("login")
    assert momentum.GoalStore(session).load().criteria == ["tests pass"]
    assert not (tmp_path / ".tarea.goal.json").exists()
    session.clear()
    assert momentum.GoalStore(session).load() is None
    assert not (tmp_path / ".login.goal.json").exists()


def test_prompt_asks_for_one_criterion_per_stated_requirement():
    # Merged criteria get ticked while a requirement inside them is still unmet.
    assert "each requirement the request states its own criterion" in momentum.PROMPT
    assert "2-6" not in momentum.PROMPT


def test_criteria_sent_as_objects_keep_their_words(tmp_path):
    # glm-5.3-flash sometimes sends [{"id": 1, "c": "..."}]: the goal must not show Python reprs.
    tool = momentum.GoalTool(momentum.GoalStore(None))
    tool.run(criteria=[{"id": 1, "c": "Keys follow the select list"}, {"id": 2, "short": "Errors are QueryError", "check_by": "tests"}, "Plain one"])
    goal = tool.store.load()
    assert goal.criteria == ["Keys follow the select list", "Errors are QueryError — tests", "Plain one"]
