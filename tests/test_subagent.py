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
    assert "No files changed" in output
    worktrees = subprocess.run(
        ["git", "worktree", "list"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout
    assert worktrees.count("\n") == 1  # only the main worktree is left


def test_spawn_agent_in_git_repo_merges_changes_into_the_real_workspace(tmp_path):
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
    assert "merged into the workspace" in output
    assert "new.txt" in output
    assert (tmp_path / "new.txt").read_text() == "made by side agent"  # merged into the real workspace

    worktrees = subprocess.run(
        ["git", "worktree", "list"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout
    assert worktrees.count("\n") == 1  # the side agent's worktree was cleaned up after merging


def test_spawn_agent_merge_conflict_leaves_markers_in_the_real_workspace(tmp_path):
    init_git_repo(tmp_path)
    (tmp_path / "shared.txt").write_text("line one\nline two\nline three\n")
    subprocess.run(["git", "add", "shared.txt"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "shared"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    read_call = ToolCall(id="1", name="read_file", arguments={"path": "shared.txt"})
    edit_call = ToolCall(
        id="2",
        name="edit_file",
        arguments={"path": "shared.txt", "old_text": "line two", "new_text": "changed by side agent"},
    )
    provider = FakeProvider(
        [
            CompletionResult(content="", tool_calls=[read_call]),
            CompletionResult(content="", tool_calls=[edit_call]),
            CompletionResult(content="Edited shared.txt."),
        ]
    )
    tool = SpawnAgentTool(tmp_path, provider, confirm=lambda detail: True)

    # Diverge the real workspace's own copy before the side agent's result comes back,
    # so its patch can't apply cleanly and must fall back to conflict markers.
    (tmp_path / "shared.txt").write_text("line one\nline two changed by the main agent\nline three\n")

    output = tool.run(task="change line two in shared.txt")

    assert "conflict markers" in output
    assert "shared.txt" in output
    assert "<<<<<<< " in (tmp_path / "shared.txt").read_text()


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


def test_spawn_agent_merges_a_file_the_real_workspace_also_created_with_the_same_content(tmp_path):
    # Two independent sequential spawns both decide to add the same file with the same
    # content — nothing to reconcile, so it should just merge cleanly.
    init_git_repo(tmp_path)
    write_call = ToolCall(id="1", name="write_file", arguments={"path": "new.txt", "content": "same content"})
    provider = FakeProvider(
        [CompletionResult(content="", tool_calls=[write_call]), CompletionResult(content="Added new.txt.")]
    )
    tool = SpawnAgentTool(tmp_path, provider, confirm=lambda detail: True)
    (tmp_path / "new.txt").write_text("same content")  # as if a prior side agent already added it

    output = tool.run(task="add new.txt")

    assert "merged into the workspace" in output
    assert (tmp_path / "new.txt").read_text() == "same content"


def test_spawn_agent_merges_several_sequential_side_agents_without_losing_either_change(tmp_path):
    init_git_repo(tmp_path)
    (tmp_path / "a.txt").write_text("a\n")
    (tmp_path / "b.txt").write_text("b\n")
    subprocess.run(["git", "add", "a.txt", "b.txt"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "more files"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    read_a = ToolCall(id="1", name="read_file", arguments={"path": "a.txt"})
    write_a = ToolCall(id="2", name="write_file", arguments={"path": "a.txt", "content": "a changed\n"})
    read_b = ToolCall(id="1", name="read_file", arguments={"path": "b.txt"})
    write_b = ToolCall(id="2", name="write_file", arguments={"path": "b.txt", "content": "b changed\n"})
    tool = SpawnAgentTool(
        tmp_path,
        FakeProvider(
            [
                CompletionResult(content="", tool_calls=[read_a]),
                CompletionResult(content="", tool_calls=[write_a]),
                CompletionResult(content="Changed a.txt."),
                CompletionResult(content="", tool_calls=[read_b]),
                CompletionResult(content="", tool_calls=[write_b]),
                CompletionResult(content="Changed b.txt."),
            ]
        ),
        confirm=lambda detail: True,
    )

    out_a = tool.run(task="change a.txt")
    out_b = tool.run(task="change b.txt")
    assert "merged into the workspace" in out_a
    assert "merged into the workspace" in out_b

    assert (tmp_path / "a.txt").read_text() == "a changed\n"
    assert (tmp_path / "b.txt").read_text() == "b changed\n"
