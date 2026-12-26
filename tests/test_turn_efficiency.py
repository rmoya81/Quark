"""Behaviors that came out of the Quark vs pi benchmark (bench/): repeated test runs,
replies spent entirely on reasoning, side agents running at the same time, and
seeing a project's layout in one call."""

import subprocess
import threading
import time

from quark.agent import MAX_IDENTICAL_SHELL_RESULTS, OVERTHINKING_NUDGE, Agent
from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.tools.base import Tool, ToolRegistry
from quark.tools.fs import ListDirTool
from quark.tools.subagent import SpawnAgentTool

from test_agent import EchoTool, FakeProvider, make_session
from test_subagent import init_git_repo


class FakeShell(Tool):
    name = "run_shell"
    description = "Run a command."
    parameters = {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}

    def run(self, command: str) -> str:
        return "6 passed in 0.10s"


class FakeEdit(Tool):
    name = "edit_file"
    description = "Edit a file."
    parameters = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}

    def run(self, path: str) -> str:
        return f"Edited {path}"


def _call(i, name, **arguments):
    return CompletionResult(content="", tool_calls=[ToolCall(id=f"c{i}", name=name, arguments=arguments)])


def test_running_the_tests_five_times_in_a_row_is_not_a_loop(tmp_path, monkeypatch):
    rounds = [_call(i, "run_shell", command="python -m pytest -q") for i in range(5)]
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(
        provider=FakeProvider([*rounds, CompletionResult(content="Stable: 5/5 green.")]),
        tools=ToolRegistry([FakeShell()]),
        session=session,
    )

    assert agent.step("run the tests 5 times") == "Stable: 5/5 green."
    outputs = [m.content for m in session.messages if m.role == "tool"]
    assert "same output" not in outputs[0]
    assert "[same output as the previous 1 identical run(s)" in outputs[1]
    assert "[repeated:" not in "".join(outputs)  # no "don't call it again" for a shell rerun
    assert "ends the turn" in outputs[MAX_IDENTICAL_SHELL_RESULTS - 2]


def test_shell_loop_still_stops_eventually(tmp_path, monkeypatch):
    rounds = [_call(i, "run_shell", command="make") for i in range(MAX_IDENTICAL_SHELL_RESULTS)]
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(provider=FakeProvider(rounds), tools=ToolRegistry([FakeShell()]), session=session)

    assert agent.step("go").startswith(f"Stopped: run_shell was called {MAX_IDENTICAL_SHELL_RESULTS} times")


def test_an_edit_resets_the_count_of_identical_results(tmp_path, monkeypatch):
    rounds = [
        _call(0, "echo", text="x"),
        _call(1, "echo", text="x"),
        _call(2, "edit_file", path="a.py"),
        _call(3, "echo", text="x"),
        _call(4, "echo", text="x"),
        CompletionResult(content="done"),
    ]
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(provider=FakeProvider(rounds), tools=ToolRegistry([EchoTool(), FakeEdit()]), session=session)

    assert agent.step("go") == "done"
    outputs = [m.content for m in session.messages if m.role == "tool"]
    assert "repeated" not in outputs[3]  # first identical call since the edit
    assert "ends the turn" in outputs[4]  # the warning comes before the stop


def test_a_reply_spent_entirely_on_reasoning_gets_a_nudge_and_another_try(tmp_path, monkeypatch):
    rounds = [
        CompletionResult(content="", stop_reason="length"),
        _call(1, "echo", text="fix"),
        CompletionResult(content="Fixed."),
    ]
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(provider=FakeProvider(rounds), tools=ToolRegistry([EchoTool()]), session=session)

    assert agent.step("fix it") == "Fixed."
    assert any(m.role == "user" and m.content == OVERTHINKING_NUDGE for m in session.messages)


def test_reasoning_only_replies_stop_after_a_few_tries(tmp_path, monkeypatch):
    rounds = [CompletionResult(content="", stop_reason="length") for _ in range(3)]
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(provider=FakeProvider(rounds), tools=ToolRegistry([EchoTool()]), session=session)

    assert "truncated" in agent.step("fix it")


def test_a_short_line_before_a_cut_off_full_of_reasoning_gets_the_nudge(tmp_path, monkeypatch):
    # Seen with glm-5.3-flash: "Now I'll rewrite the evaluator." then 16K tokens of reasoning
    # and the cut. That's not an answer: the turn must go on, as for an empty reply.
    rounds = [
        CompletionResult(content="Now I'll rewrite the evaluator.", stop_reason="length", usage={"input": 9000, "output": 16384}),
        _call(1, "echo", text="fix"),
        CompletionResult(content="Fixed."),
    ]
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(provider=FakeProvider(rounds), tools=ToolRegistry([EchoTool()]), session=session)

    assert agent.step("fix it") == "Fixed."
    assert any(m.role == "user" and m.content == OVERTHINKING_NUDGE for m in session.messages)


def test_a_long_answer_cut_off_still_ends_the_turn(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    answer = "The parser works like this. " * 200  # ~5,600 characters for 1,500 tokens
    agent = Agent(
        provider=FakeProvider([CompletionResult(content=answer, stop_reason="length", usage={"input": 100, "output": 1500})]),
        tools=ToolRegistry([EchoTool()]),
        session=session,
    )

    assert agent.step("explain").startswith("The parser works")


def test_a_cut_off_reply_with_text_still_ends_the_turn(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(
        provider=FakeProvider([CompletionResult(content="Here is half", stop_reason="length")]),
        tools=ToolRegistry([EchoTool()]),
        session=session,
    )

    assert agent.step("explain").startswith("Here is half")


class SlowSpawn(Tool):
    """Records how many calls run at once."""

    name = "spawn_agent"
    description = "Spawn."
    parameters = {"type": "object", "properties": {"task": {"type": "string"}}, "required": ["task"]}
    parallel_safe = True

    def __init__(self):
        self.running = 0
        self.peak = 0
        self.lock = threading.Lock()

    def run(self, task: str) -> str:
        with self.lock:
            self.running += 1
            self.peak = max(self.peak, self.running)
        time.sleep(0.2)
        with self.lock:
            self.running -= 1
        return f"done: {task}"


def _spawns(*tasks):
    return CompletionResult(
        content="",
        tool_calls=[ToolCall(id=f"s{i}", name="spawn_agent", arguments={"task": t}) for i, t in enumerate(tasks)],
    )


def test_side_agents_in_one_response_run_at_the_same_time(tmp_path, monkeypatch):
    spawn = SlowSpawn()
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(
        provider=FakeProvider([_spawns("a", "b", "c", "d"), CompletionResult(content="all merged")]),
        tools=ToolRegistry([spawn]),
        session=session,
    )

    started = time.monotonic()
    assert agent.step("fix four modules") == "all merged"
    assert spawn.peak == 4
    assert time.monotonic() - started < 0.6  # not 4 x 0.2 s
    outputs = [(m.tool_call_id, m.content) for m in session.messages if m.role == "tool"]
    assert outputs == [("s0", "done: a"), ("s1", "done: b"), ("s2", "done: c"), ("s3", "done: d")]


def test_side_agents_run_one_by_one_when_they_need_approval(tmp_path, monkeypatch):
    spawn = SlowSpawn()
    spawn.parallel_safe = False
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(
        provider=FakeProvider([_spawns("a", "b"), CompletionResult(content="ok")]),
        tools=ToolRegistry([spawn]),
        session=session,
    )

    agent.step("go")
    assert spawn.peak == 1


def test_side_agents_keep_their_order_next_to_an_edit(tmp_path, monkeypatch):
    spawn = SlowSpawn()
    calls = [
        ToolCall(id="e", name="edit_file", arguments={"path": "a.py"}),
        ToolCall(id="s0", name="spawn_agent", arguments={"task": "a"}),
        ToolCall(id="s1", name="spawn_agent", arguments={"task": "b"}),
    ]
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(
        provider=FakeProvider([CompletionResult(content="", tool_calls=calls), CompletionResult(content="ok")]),
        tools=ToolRegistry([spawn, FakeEdit()]),
        session=session,
    )

    agent.step("go")
    assert spawn.peak == 1  # the edit must land before the side agents copy the workspace


class TaskProvider(Provider):
    """Each side agent writes the file its task names, then answers; safe to call from threads."""

    name = "fake"

    def __init__(self):
        super().__init__(api_key="fake", model="fake")

    def complete(self, messages, tools, system, on_delta=None) -> CompletionResult:
        task = messages[0].content
        if any(m.role == "tool" for m in messages):
            return CompletionResult(content=f"wrote {task}")
        time.sleep(0.1)
        return CompletionResult(
            content="",
            tool_calls=[ToolCall(id="w", name="write_file", arguments={"path": task, "content": f"{task}\n"})],
        )


def test_real_side_agents_in_parallel_all_merge_back_and_report_their_diff(tmp_path):
    init_git_repo(tmp_path)
    tool = SpawnAgentTool(tmp_path, TaskProvider(), confirm=None)
    from quark.tools.approval import approve_all

    tool.confirm = approve_all
    assert tool.parallel_safe

    names = [f"m{i}.txt" for i in range(4)]
    results: dict[str, str] = {}
    threads = [threading.Thread(target=lambda n=n: results.__setitem__(n, tool.run(task=n))) for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    for name in names:
        assert (tmp_path / name).read_text() == f"{name}\n"
        assert f"+{name}" in results[name]  # the diff comes back with the answer
    worktrees = subprocess.run(["git", "worktree", "list"], cwd=tmp_path, capture_output=True, text=True).stdout
    assert worktrees.count("\n") == 1


def test_list_dir_with_depth_shows_the_layout_in_one_call(tmp_path):
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "a.py").write_text("")
    (tmp_path / "pkg" / "sub" / "b.py").write_text("")
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    (tmp_path / "top.txt").write_text("")
    tool = ListDirTool(tmp_path)

    shallow = tool.run(".")
    assert shallow.splitlines() == ["d node_modules", "d pkg", "f top.txt"]

    deep = tool.run(".", depth=3)
    assert "d node_modules/ (not listed)" in deep
    assert "  f a.py" in deep
    assert "    f b.py" in deep
    assert "d x" not in deep

    capped = tool.run(".", depth=3, limit=2)
    assert "more; pass a larger limit" in capped


def test_a_shell_command_that_changes_files_resets_the_count_too(tmp_path, monkeypatch):
    # Fixing with sed or a script between test runs is real work, not a loop.
    workspace = tmp_path / "project"
    workspace.mkdir()
    target = workspace / "a.py"
    target.write_text("0\n")

    class EditingShell(FakeShell):
        def run(self, command: str) -> str:
            if command.startswith("sed"):
                target.write_text(target.read_text() + "1\n")
                return ""
            return "1 failed"

    rounds = []
    for i in range(MAX_IDENTICAL_SHELL_RESULTS + 2):
        rounds.append(_call(2 * i, "run_shell", command="python -m pytest -q"))
        rounds.append(_call(2 * i + 1, "run_shell", command=f"sed -i 's/x/y{i}/' a.py"))
    session = make_session(tmp_path, monkeypatch)
    agent = Agent(provider=FakeProvider([*rounds, CompletionResult(content="Fixed.")]), tools=ToolRegistry([EditingShell()]), session=session)
    agent.workspace = workspace
    assert agent.step("fix it") == "Fixed."


def test_a_reply_spent_on_reasoning_gives_one_notice_with_what_to_change(tmp_path, monkeypatch):
    rounds = [
        CompletionResult(content="", stop_reason="length", usage={"input": 9000, "output": 32000}),
        _call(1, "echo", text="fix"),
        CompletionResult(content="", stop_reason="length", usage={"input": 9500, "output": 32000}),
        CompletionResult(content="Fixed."),
    ]
    session = make_session(tmp_path, monkeypatch)
    provider = FakeProvider(rounds)
    provider.supports_effort, provider.effort = True, None
    agent = Agent(provider=provider, tools=ToolRegistry([EchoTool()]), session=session)

    assert agent.step("fix it") == "Fixed."
    notices = agent.pop_notices()
    assert len(notices) == 1  # once, not after every cut-off reply
    assert "up to the output limit" in notices[0] and "--effort low or medium" in notices[0] and "--max-tokens" in notices[0]


def test_the_notice_leaves_out_effort_when_it_is_already_set(tmp_path, monkeypatch):
    rounds = [CompletionResult(content="", stop_reason="length"), CompletionResult(content="Done.")]
    session = make_session(tmp_path, monkeypatch)
    provider = FakeProvider(rounds)
    provider.supports_effort, provider.effort = True, "low"
    agent = Agent(provider=provider, tools=ToolRegistry([EchoTool()]), session=session)

    agent.step("fix it")
    (notice,) = agent.pop_notices()
    assert "--effort" not in notice and "--max-tokens" in notice
