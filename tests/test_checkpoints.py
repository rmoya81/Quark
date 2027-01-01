import shutil

import pytest

from quark.agent import Agent
from quark.checkpoints import (
    CheckpointStore,
    describe_rewind,
    restore_point,
    rewind_command,
    rewind_session,
    undo_back,
)
from quark.message import Message, ToolCall
from quark.providers.base import CompletionResult
from quark.session import Session
from quark.tools import default_registry

from test_agent import FakeProvider

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def write_call(call_id, path, content):
    return ToolCall(id=call_id, name="write_file", arguments={"path": path, "content": content})


def make_agent(tmp_path, monkeypatch, responses, workspace=None):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = workspace or tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    agent = Agent(
        provider=FakeProvider(responses),
        tools=default_registry(workspace=workspace),
        session=Session("main", workspace=workspace),
        checkpoints=CheckpointStore(workspace),
    )
    return agent, workspace


def test_snapshot_and_restore_outside_git(tmp_path):
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    (ws / "a.txt").write_text("one")
    (ws / "gone.txt").write_text("keep me")
    store = CheckpointStore(ws)
    first = store.snapshot()

    (ws / "a.txt").write_text("two")
    (ws / "gone.txt").unlink()
    (ws / "sub" / "new.txt").write_text("new")
    assert store.snapshot() != first

    restored = store.restore(first)

    assert (ws / "a.txt").read_text() == "one"
    assert (ws / "gone.txt").read_text() == "keep me"
    assert not (ws / "sub" / "new.txt").exists()
    assert restored.files == ["a.txt", "gone.txt", "sub/new.txt"]
    # And the restore itself can be undone.
    store.restore(restored.saved)
    assert (ws / "a.txt").read_text() == "two"
    assert (ws / "sub" / "new.txt").read_text() == "new"


def test_snapshot_reuses_id_when_nothing_changed(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("one")
    store = CheckpointStore(ws)
    assert store.snapshot() == store.snapshot()


def test_inside_a_git_repo_leaves_the_project_repo_alone_and_honours_gitignore(tmp_path):
    import subprocess

    ws = tmp_path / "ws"
    ws.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    (ws / ".gitignore").write_text("build/\n")
    (ws / "build").mkdir()
    (ws / "build" / "out.bin").write_text("generated")
    (ws / "a.txt").write_text("one")
    store = CheckpointStore(ws)
    first = store.snapshot()
    (ws / "a.txt").write_text("two")
    (ws / "build" / "out.bin").write_text("regenerated")

    store.restore(first)

    assert (ws / "a.txt").read_text() == "one"
    assert (ws / "build" / "out.bin").read_text() == "regenerated"  # ignored: never touched
    status = subprocess.run(["git", "status", "--porcelain"], cwd=ws, capture_output=True, text=True).stdout
    assert "a.txt" in status  # still untracked in the user's repo: no commits, no index changes there
    log = subprocess.run(["git", "log"], cwd=ws, capture_output=True, text=True)
    assert log.returncode != 0  # the project's repo still has no commits


def test_too_many_files_disables_checkpoints(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.checkpoints.MAX_FILES", 3)
    ws = tmp_path / "ws"
    ws.mkdir()
    for n in range(5):
        (ws / f"{n}.txt").write_text(str(n))
    store = CheckpointStore(ws)
    with pytest.raises(Exception):
        store.snapshot()
    assert not store.enabled


def test_agent_records_a_checkpoint_only_before_changing_files(tmp_path, monkeypatch):
    read = ToolCall(id="r", name="read_file", arguments={"path": "a.txt"})
    agent, ws = make_agent(
        tmp_path,
        monkeypatch,
        [
            CompletionResult(content="", tool_calls=[read]),
            CompletionResult(content="", tool_calls=[write_call("w", "a.txt", "changed")]),
            CompletionResult(content="done"),
        ],
    )
    (ws / "a.txt").write_text("original")
    agent.step("change a.txt")

    checkpoints = [m.checkpoint for m in agent.session.messages if m.checkpoint]
    assert len(checkpoints) == 1
    # Saved with the session.
    reloaded = Session("main", workspace=ws)
    assert [m.checkpoint for m in reloaded.messages if m.checkpoint] == checkpoints


def test_undo_restores_files_and_drops_the_turn(tmp_path, monkeypatch):
    agent, ws = make_agent(
        tmp_path,
        monkeypatch,
        [
            CompletionResult(content="", tool_calls=[write_call("1", "a.txt", "v1")]),
            CompletionResult(content="first done"),
            CompletionResult(content="", tool_calls=[write_call("2", "a.txt", "v2"), write_call("3", "b.txt", "b")]),
            CompletionResult(content="second done"),
        ],
    )
    agent.step("first")
    agent.step("second")
    assert (ws / "a.txt").read_text() == "v2"

    result = rewind_command(agent, "", undo=True)

    assert (ws / "a.txt").read_text() == "v1"
    assert not (ws / "b.txt").exists()
    assert result.restored == ["a.txt", "b.txt"]
    assert agent.session.messages[-1].content == "first done"
    assert "Undid the last turn" in describe_rewind(result, undo=True)
    assert "quark checkpoints restore" in describe_rewind(result, undo=True)
    assert result.abandoned.parent["files"] == result.saved

    # Undo again: back to before the first turn, when a.txt didn't exist.
    rewind_command(agent, "", undo=True)
    assert not (ws / "a.txt").exists()
    assert agent.session.messages == []
    with pytest.raises(ValueError):
        rewind_command(agent, "", undo=True)


def test_rewind_keep_files_only_rewinds_the_conversation(tmp_path, monkeypatch):
    agent, ws = make_agent(
        tmp_path,
        monkeypatch,
        [
            CompletionResult(content="", tool_calls=[write_call("1", "a.txt", "v1")]),
            CompletionResult(content="done"),
        ],
    )
    agent.step("write")
    result = rewind_command(agent, "4 --keep-files")
    assert result.restored == []
    assert (ws / "a.txt").read_text() == "v1"
    assert agent.session.messages == []


def test_rewind_to_mid_history_restores_to_the_first_dropped_change(tmp_path, monkeypatch):
    agent, ws = make_agent(
        tmp_path,
        monkeypatch,
        [
            CompletionResult(content="", tool_calls=[write_call("1", "a.txt", "v1")]),
            CompletionResult(content="one"),
            CompletionResult(content="just talking"),
            CompletionResult(content="", tool_calls=[write_call("2", "a.txt", "v2")]),
            CompletionResult(content="three"),
        ],
    )
    agent.step("one")
    agent.step("two")
    agent.step("three")
    # Drop turns two and three (2 + 4 messages): the files go back to after turn one.
    result = rewind_session(agent.session, 6, agent.checkpoints)
    assert (ws / "a.txt").read_text() == "v1"
    assert result.restored == ["a.txt"]


def test_rewind_without_a_change_in_the_dropped_part_touches_no_files(tmp_path, monkeypatch):
    agent, ws = make_agent(
        tmp_path,
        monkeypatch,
        [
            CompletionResult(content="", tool_calls=[write_call("1", "a.txt", "v1")]),
            CompletionResult(content="one"),
            CompletionResult(content="just talking"),
        ],
    )
    agent.step("one")
    agent.step("two")
    (ws / "a.txt").write_text("edited by hand")
    result = rewind_command(agent, "", undo=True)
    assert result.restored == []
    assert (ws / "a.txt").read_text() == "edited by hand"


def test_restore_point_and_undo_back():
    session = Session.__new__(Session)
    session.messages = [
        Message(role="user", content="u1"),
        Message(role="assistant", content="", checkpoint="aaa"),
        Message(role="tool", content="ok"),
        Message(role="assistant", content="a1"),
        Message(role="user", content="u2"),
        Message(role="assistant", content="", checkpoint="bbb"),
    ]
    assert restore_point(session, 0) == "aaa"
    assert restore_point(session, 2) == "bbb"
    assert restore_point(session, 6) is None
    assert undo_back(session) == 2


def test_checkpoint_survives_serialization_and_is_omitted_when_unset():
    assert "checkpoint" not in Message(role="assistant", content="x").to_dict()
    data = Message(role="assistant", content="x", checkpoint="abc").to_dict()
    assert Message.from_dict(data).checkpoint == "abc"


def test_no_checkpoints_when_store_is_none(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    ws = tmp_path / "ws"
    ws.mkdir()
    agent = Agent(
        provider=FakeProvider(
            [CompletionResult(content="", tool_calls=[write_call("1", "a.txt", "v1")]), CompletionResult(content="ok")]
        ),
        tools=default_registry(workspace=ws),
        session=Session("main", workspace=ws),
    )
    agent.step("write")
    assert not any(m.checkpoint for m in agent.session.messages)
    result = rewind_command(agent, "", undo=True)
    assert result.restored == [] and result.files_error is None
    assert (ws / "a.txt").read_text() == "v1"


def test_cli_checkpoints_list_and_restore(tmp_path, monkeypatch, capsys):
    from quark.cli import main

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("one")
    first = CheckpointStore(ws).snapshot()
    (ws / "a.txt").write_text("two")

    assert main(["--workspace", str(ws), "checkpoints", "list"]) == 0
    assert first[:12] in capsys.readouterr().out
    assert main(["--workspace", str(ws), "checkpoints", "restore", first[:12]]) == 0
    assert (ws / "a.txt").read_text() == "one"
    assert "To undo this" in capsys.readouterr().out


def test_undo_keeps_files_changed_by_hand_after_the_turn(tmp_path, monkeypatch):
    agent, ws = make_agent(
        tmp_path,
        monkeypatch,
        [
            CompletionResult(content="", tool_calls=[write_call("1", "a.txt", "by agent")]),
            CompletionResult(content="done"),
        ],
    )
    (ws / "notes.txt").write_text("mine")
    agent.step("change a.txt")
    assert agent.session.messages[-1].checkpoint_after
    (ws / "notes.txt").write_text("mine, edited after the turn")
    (ws / "other.txt").write_text("new by hand")
    result = rewind_command(agent, "", undo=True)

    assert result.restored == ["a.txt"]
    assert not (ws / "a.txt").exists()
    assert (ws / "notes.txt").read_text() == "mine, edited after the turn"
    assert (ws / "other.txt").read_text() == "new by hand"


def test_turn_files_lists_what_a_turn_added_or_changed_however_it_did_it(tmp_path, monkeypatch):
    """The Download buttons under an answer: a file a command made counts, like one written
    with write_file; a file it deleted doesn't."""
    import sys

    from quark.checkpoints import turn_files

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "old.txt").write_text("bye")
    (ws / "keep.txt").write_text("v1")
    script = "import pathlib; pathlib.Path('informe.pdf').write_bytes(b'%PDF-1.4'); pathlib.Path('old.txt').unlink(); pathlib.Path('keep.txt').write_text('v2')"
    python = sys.executable.replace("\\", "/")  # Windows runs commands through bash
    shell = ToolCall(id="s", name="run_shell", arguments={"command": f'"{python}" -c "{script}"'})
    agent = Agent(
        provider=FakeProvider(
            [
                CompletionResult(content="", tool_calls=[write_call("w", "docs/nuevo.md", "# hola"), shell]),
                CompletionResult(content="done"),
            ]
        ),
        tools=default_registry(workspace=ws, allow_shell=True, shell_auto=True),
        session=Session("main", workspace=ws),
        checkpoints=CheckpointStore(ws),
    )
    agent.step("make the report")
    assert (ws / "informe.pdf").exists(), [m.content for m in agent.session.messages if m.role == "tool"]
    assert sorted(turn_files(agent.checkpoints, agent.session.messages)) == ["docs/nuevo.md", "informe.pdf", "keep.txt"]
    assert turn_files(None, agent.session.messages) == []
    # A turn that changed nothing lists nothing.
    agent.provider = FakeProvider([CompletionResult(content="just talking")])
    agent.step("thanks")
    last = agent.session.messages[-2:]
    assert turn_files(agent.checkpoints, last) == []
