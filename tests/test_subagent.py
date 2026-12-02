import subprocess

from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.tools.subagent import SpawnAgentTool, build_subagent_tool


class FakeProvider(Provider):
    name = "fake"

    def __init__(self, responses: list[CompletionResult]):
        super().__init__(api_key="fake", model="fake")
        self._responses = list(responses)

    def complete(self, messages, tools, system, on_delta=None) -> CompletionResult:
        result = self._responses.pop(0)
        if on_delta and result.content:
            on_delta(result.content)
        return result


def init_git_repo(path) -> None:
    run = lambda *args: subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
    run("init", "-q")
    run("-c", "user.name=Test", "-c", "user.email=test@example.com", "config", "user.name", "Test")
    (path / "README.md").write_text("hello\n")
    run("add", "README.md")
    run("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "init")


def test_build_subagent_tool_off_by_default():
    assert build_subagent_tool(None, None, "off") is None


def test_build_subagent_tool_needs_a_provider():
    assert build_subagent_tool(None, None, "auto") is None


def test_spawn_agent_rejected_without_approval(tmp_path):
    init_git_repo(tmp_path)
    tool = SpawnAgentTool(tmp_path, FakeProvider([]), confirm=lambda detail: False)

    output = tool.run(task="do something")

    assert output == "Error: side agent rejected by user"


def test_spawn_agent_rejects_empty_task(tmp_path):
    tool = SpawnAgentTool(tmp_path, FakeProvider([]), confirm=lambda detail: True)

    assert tool.run(task="   ") == "Error: task is empty"


def test_spawn_agent_in_git_repo_removes_worktree_when_nothing_changed(tmp_path):
    init_git_repo(tmp_path)
    provider = FakeProvider([CompletionResult(content="Nothing needed changing.")])
    tool = SpawnAgentTool(tmp_path, provider, confirm=lambda detail: True)

    output = tool.run(task="look around, change nothing")

    assert "Nothing needed changing." in output
    assert "worktree was removed" in output
    worktrees = subprocess.run(
        ["git", "worktree", "list"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout
    assert worktrees.count("\n") == 1  # only the main worktree is left


def test_spawn_agent_in_git_repo_keeps_worktree_with_changes(tmp_path):
    init_git_repo(tmp_path)
    write_call = ToolCall(id="1", name="write_file", arguments={"path": "new.txt", "content": "made by side agent"})
    provider = FakeProvider(
        [
            CompletionResult(content="", tool_calls=[write_call]),
            CompletionResult(content="Added new.txt."),
        ]
    )
    tool = SpawnAgentTool(tmp_path, provider, confirm=lambda detail: True)

    output = tool.run(task="add new.txt")

    assert "Added new.txt." in output
    assert "Side agent finished" in output
    assert "new.txt" in output
    assert "worktree at" in output
    assert not (tmp_path / "new.txt").exists()  # the real workspace is untouched

    worktrees = subprocess.run(
        ["git", "worktree", "list"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout
    assert worktrees.count("\n") == 2  # main worktree + the side agent's


def test_spawn_agent_outside_git_repo_copies_the_workspace(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("original")
    provider = FakeProvider([CompletionResult(content="Looked around.")])
    tool = SpawnAgentTool(workspace, provider, confirm=lambda detail: True)

    output = tool.run(task="look around")

    assert "Looked around." in output
    assert "isolated copy at" in output
    assert "not under version control" in output


def test_spawn_agent_approval_question_disappears_in_auto_mode(tmp_path):
    from quark.tools.approval import approve_all

    tool = SpawnAgentTool(tmp_path, FakeProvider([]), confirm=approve_all)

    assert "approval" not in tool.description.lower()
