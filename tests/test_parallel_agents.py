"""More side agents at once (--max-agents), within the disk, and nothing lost on the merge
back (front 3 of the 2026-12-23 plan)."""

import shutil
import subprocess
import threading
import time
import traceback
from collections import namedtuple
from pathlib import Path

import pytest

from quark import config
from quark.agent import Agent
from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.tools.approval import approve_all
from quark.tools.base import ToolRegistry
from quark.tools.subagent import SpawnAgentTool

from test_agent import FakeProvider, make_session
from test_subagent import init_git_repo

LINES = 40


class LineEditor(Provider):
    """Side agent for a task "line N": reads lines.txt and changes line N. Counts how many
    run at once. "same" tasks all change line 1 to their own text."""

    name = "fake"

    def __init__(self):
        super().__init__(api_key="fake", model="fake")
        # Side agents run on shallow copies of the provider, so the counters live in a shared dict.
        self.state = {"lock": threading.Lock(), "running": 0, "peak": 0}
        self.delay = 3  # about one reply of a fast local model
        # When set: the first reply also waits (up to 20 s) until this many run at once, so a slow
        # machine preparing the side agents' folders one after another can't lower the peak.
        self.expect: int | None = None

    @property
    def peak(self):
        return self.state["peak"]

    def complete(self, messages, tools, system, on_delta=None):
        task = messages[0].content
        done = [m for m in messages if m.role == "tool"]
        if not done:
            state = self.state
            with state["lock"]:
                state["running"] += 1
                state["peak"] = max(state["peak"], state["running"])
            time.sleep(self.delay)
            deadline = time.monotonic() + 20
            while self.expect and state["peak"] < self.expect and time.monotonic() < deadline:
                time.sleep(0.05)
            with state["lock"]:
                state["running"] -= 1
            return CompletionResult(content="", tool_calls=[ToolCall(id="r", name="read_file", arguments={"path": "lines.txt"})])
        if len(done) == 1:
            kind, number = task.split()
            old = f"line {1 if kind == 'same' else number}\n"
            new = f"changed by {kind} {number}\n"
            return CompletionResult(
                content="", tool_calls=[ToolCall(id="e", name="edit_file", arguments={"path": "lines.txt", "old_text": old, "new_text": new})]
            )
        return CompletionResult(content=f"done {task}")


def _repo(tmp_path):
    init_git_repo(tmp_path)
    (tmp_path / "lines.txt").write_text("".join(f"line {i}\n" for i in range(1, LINES + 1)))
    subprocess.run(["git", "add", "lines.txt"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-qm", "lines"],
        cwd=tmp_path,
        check=True,
    )


TRACEBACKS: list[str] = []


def _traced(spawn):
    """Keeps the traceback of a side agent that raised, which the tool result only names."""
    run = spawn.run

    def traced(*args, **kwargs):
        try:
            return run(*args, **kwargs)
        except Exception:
            TRACEBACKS.append(traceback.format_exc())
            raise

    spawn.run = traced
    return spawn


def _results(agent):
    """What the side agents answered, to show when one of these tests fails."""
    answers = "\n---\n".join(m.content[:600] for m in agent.session.messages if m.role == "tool")
    return answers + "\n".join(TRACEBACKS[:2])


def _spawns(tasks):
    return CompletionResult(
        content="", tool_calls=[ToolCall(id=f"s{i}", name="spawn_agent", arguments={"task": t}) for i, t in enumerate(tasks)]
    )


def test_max_agents_setting(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "load_saved_config", lambda: {})
    monkeypatch.delenv("QUARK_MAX_AGENTS", raising=False)
    assert config.resolve_max_agents() == 4
    monkeypatch.setenv("QUARK_MAX_AGENTS", "12")
    assert config.resolve_max_agents() == 12
    assert config.resolve_max_agents(500) == 64
    with pytest.raises(ValueError):
        config.resolve_max_agents(0)
    monkeypatch.delenv("QUARK_MAX_AGENTS")
    monkeypatch.setattr(config, "load_saved_config", lambda: {"max_agents": 8})
    assert config.resolve_max_agents() == 8


def test_twenty_side_agents_at_once_all_edits_merged(tmp_path, monkeypatch):
    _repo(tmp_path)
    provider = LineEditor()
    provider.expect = 20
    spawn = _traced(SpawnAgentTool(tmp_path, provider, confirm=approve_all))
    spawn.set_max_parallel(20)
    assert "run at the same time (up to 20)" in spawn.description
    tasks = [f"line {n}" for n in range(1, 21)]
    agent = Agent(
        provider=FakeProvider([_spawns(tasks), CompletionResult(content="all done")]),
        tools=ToolRegistry([spawn]),
        session=make_session(tmp_path / "s", monkeypatch),
    )
    started = time.monotonic()
    assert agent.step("change twenty lines") == "all done"  # 20 calls in one response are allowed
    assert provider.peak == 20, _results(agent)
    assert time.monotonic() - started < 20 * 3  # one after another would take longer
    text = (tmp_path / "lines.txt").read_text()
    for n in range(1, 21):
        assert f"changed by line {n}\n" in text
    assert "line 21\n" in text and "<<<<<<<" not in text
    worktrees = subprocess.run(["git", "worktree", "list"], cwd=tmp_path, capture_output=True, text=True).stdout
    assert worktrees.count("\n") == 1


def test_the_limit_holds(tmp_path, monkeypatch):
    _repo(tmp_path)
    provider = LineEditor()
    provider.delay = 0.5
    spawn = _traced(SpawnAgentTool(tmp_path, provider, confirm=approve_all))
    spawn.set_max_parallel(3)
    agent = Agent(
        provider=FakeProvider([_spawns([f"line {n}" for n in (1, 5, 9, 13, 17, 21)]), CompletionResult(content="ok")]),
        tools=ToolRegistry([spawn]),
        session=make_session(tmp_path / "s", monkeypatch),
    )
    agent.step("go")
    assert provider.peak == 3, _results(agent)
    text = (tmp_path / "lines.txt").read_text()
    assert all(f"changed by line {n}\n" in text for n in (1, 5, 9, 13, 17, 21))


def test_same_line_edits_at_once_keep_every_version(tmp_path, monkeypatch):
    _repo(tmp_path)
    provider = LineEditor()
    provider.delay = 0.5
    spawn = _traced(SpawnAgentTool(tmp_path, provider, confirm=approve_all))
    spawn.set_max_parallel(5)
    agent = Agent(
        provider=FakeProvider([_spawns([f"same {n}" for n in range(1, 6)]), CompletionResult(content="ok")]),
        tools=ToolRegistry([spawn]),
        session=make_session(tmp_path / "s", monkeypatch),
    )
    agent.step("go")
    text = (tmp_path / "lines.txt").read_text()
    # Five agents changed the same line: one merged cleanly, the others left conflict
    # markers, and every one of the five versions is in the file.
    for n in range(1, 6):
        assert f"changed by same {n}" in text, _results(agent)
    outputs = [m.content for m in agent.session.messages if m.role == "tool"]
    assert sum("conflict markers" in o for o in outputs) == 4


def test_neighbouring_line_edits_merge_without_conflict():
    from quark.tools.subagent import _merge_side_by_side

    base = b"a\nb\nc\nd\n"
    assert _merge_side_by_side(base, b"A\nb\nc\nd\n", b"a\nB\nc\nd\n") == b"A\nB\nc\nd\n"
    assert _merge_side_by_side(base, b"a\nb\nc\nd\nend\n", b"start\na\nb\nc\nd\n") == b"start\na\nb\nc\nd\nend\n"
    assert _merge_side_by_side(base, b"A\nb\nc\nd\n", b"X\nb\nc\nd\n") is None  # same line
    assert _merge_side_by_side(base, b"a\nnew1\nb\nc\nd\n", b"a\nnew2\nb\nc\nd\n") is None  # same spot
    assert _merge_side_by_side(base, b"a\nc\nd\n", b"a\nB\nc\nd\n") is None  # deleted vs changed
    assert _merge_side_by_side(b"\xff\n", b"\xfe\n", b"\xfd\n") is None


def test_the_disk_lowers_how_many_run_at_once(tmp_path, monkeypatch):
    _repo(tmp_path)
    (tmp_path / "big.bin").write_bytes(b"x" * 1024 * 1024)
    spawn = SpawnAgentTool(tmp_path, LineEditor(), confirm=approve_all)
    spawn.set_max_parallel(10)
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr("quark.tools.subagent.DISK_RESERVE_BYTES", 0)
    from quark.tools.subagent import _workspace_bytes

    each = _workspace_bytes(tmp_path)
    assert each > 1024 * 1024
    monkeypatch.setattr("quark.tools.subagent.shutil.disk_usage", lambda path: Usage(0, 0, 3 * each + 10))
    limit, note = spawn.parallel_limit(10)
    assert limit == 3 and "instead of 10" in note
    monkeypatch.setattr("quark.tools.subagent.shutil.disk_usage", lambda path: Usage(0, 0, 10**12))
    assert spawn.parallel_limit(10) == (10, None)
    assert spawn.parallel_limit(2) == (2, None)


class Writer(Provider):
    name = "fake"

    def __init__(self, calls):
        super().__init__(api_key="fake", model="fake")
        self.calls = calls

    def complete(self, messages, tools, system, on_delta=None):
        step = sum(m.role == "tool" for m in messages)
        if step < len(self.calls):
            name, args = self.calls[step]
            return CompletionResult(content="", tool_calls=[ToolCall(id=f"c{step}", name=name, arguments=args)])
        return CompletionResult(content="done")


def test_files_ignored_by_git_are_not_lost(tmp_path):
    _repo(tmp_path)
    (tmp_path / ".gitignore").write_text(".env\n*.log\n")
    spawn = SpawnAgentTool(
        tmp_path,
        Writer([("write_file", {"path": ".env", "content": "TOKEN=abc\n"}), ("write_file", {"path": "notes.txt", "content": "n\n"})]),
        confirm=approve_all,
    )
    result = spawn.run(task="set up")
    assert (tmp_path / "notes.txt").exists()
    assert not (tmp_path / ".env").exists()
    assert "files ignored by .gitignore aren't merged" in result and ".env" in result
    kept = result.split("worktree at ")[1].split(" ")[0]
    assert (tmp_path.parent / kept).exists() or __import__("pathlib").Path(kept, ".env").read_text() == "TOKEN=abc\n"


def test_a_deletion_that_loses_to_a_workspace_change_is_said(tmp_path):
    _repo(tmp_path)
    workspace_file = tmp_path / "lines.txt"

    class DeleteWhileUserEdits(Writer):
        def complete(self, messages, tools, system, on_delta=None):
            result = super().complete(messages, tools, system, on_delta)
            if not result.tool_calls:
                workspace_file.write_text("the user changed it\n")  # meanwhile, in the workspace
            return result

    spawn = SpawnAgentTool(
        tmp_path,
        DeleteWhileUserEdits([("read_file", {"path": "lines.txt"}), ("delete_file", {"path": "lines.txt"})]),
        confirm=approve_all,
    )
    result = spawn.run(task="remove lines.txt")
    assert workspace_file.read_text() == "the user changed it\n"
    assert "the side agent deleted it, but it changed in the workspace meanwhile" in result
    assert "conflict markers" not in result


def test_a_file_that_cant_be_read_doesnt_stop_the_side_agent(tmp_path, monkeypatch):
    # On Windows a file another program holds open (the conversation's own lock file, when it
    # lives in the project) can't be copied; the side agent starts without it and says so.
    _repo(tmp_path)
    (tmp_path / "busy.lock").write_text("held")
    copy = shutil.copy2

    def copy2(source, target, *args, **kwargs):
        if Path(source).name == "busy.lock":
            raise PermissionError(13, "Permission denied")
        return copy(source, target, *args, **kwargs)

    monkeypatch.setattr(shutil, "copy2", copy2)
    provider = LineEditor()
    provider.delay = 0
    spawn = _traced(SpawnAgentTool(tmp_path, provider, confirm=approve_all))
    answer = spawn.run("line 3")
    assert "changed by line 3\n" in (tmp_path / "lines.txt").read_text(), answer
    assert "couldn't be read: busy.lock" in answer
    assert (tmp_path / "busy.lock").read_text() == "held"
