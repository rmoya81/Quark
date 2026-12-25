from quark.tools import default_registry
from quark.tools.evidence import FileEvidence
from quark.tools.fs import DeleteFileTool, EditFileTool, ReadFileTool, WriteFileTool
from quark.tools.shell import RunShellTool


def _tools(tmp_path):
    evidence = FileEvidence()
    return (
        evidence,
        ReadFileTool(tmp_path, evidence),
        EditFileTool(tmp_path, evidence),
        WriteFileTool(tmp_path, evidence),
        DeleteFileTool(tmp_path, evidence),
    )


def test_edit_without_read_is_rejected(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("hello\n")
    _, _, edit, _, _ = _tools(tmp_path)

    result = edit.run(path="a.txt", old_text="hello", new_text="bye")

    assert "read a.txt with read_file" in result
    assert target.read_text() == "hello\n"


def test_edit_after_read_succeeds(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("hello\n")
    _, read, edit, _, _ = _tools(tmp_path)

    read.run(path="a.txt")
    result = edit.run(path="a.txt", old_text="hello", new_text="bye")

    assert result == "Edited a.txt"
    assert target.read_text() == "bye\n"


def test_external_change_after_read_requires_reread(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("hello\n")
    _, read, edit, _, _ = _tools(tmp_path)
    read.run(path="a.txt")

    target.write_text("hello world\n")
    result = edit.run(path="a.txt", old_text="hello", new_text="bye")

    assert "changed since it was last read" in result
    assert target.read_text() == "hello world\n"

    read.run(path="a.txt")
    assert edit.run(path="a.txt", old_text="world", new_text="there") == "Edited a.txt"
    assert target.read_text() == "hello there\n"


def test_consecutive_edits_do_not_need_reread(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("one\ntwo\n")
    _, read, edit, _, _ = _tools(tmp_path)
    read.run(path="a.txt")

    assert edit.run(path="a.txt", old_text="one", new_text="uno") == "Edited a.txt"
    assert edit.run(path="a.txt", old_text="uno\ntwo", new_text="uno\ndos") == "Edited a.txt"
    assert target.read_text() == "uno\ndos\n"


def test_edit_outside_partial_read_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.fs.MAX_READ_LINES", 3)
    target = tmp_path / "big.txt"
    target.write_text("".join(f"line {i}\n" for i in range(10)))
    _, read, edit, _, _ = _tools(tmp_path)

    first = read.run(path="big.txt")
    assert "offset=4" in first

    result = edit.run(path="big.txt", old_text="line 8", new_text="eight")
    assert "not in the part of big.txt you have read" in result

    assert edit.run(path="big.txt", old_text="line 1", new_text="one") == "Edited big.txt"


def test_read_offset_continues_where_previous_read_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.fs.MAX_READ_LINES", 3)
    (tmp_path / "big.txt").write_text("".join(f"line {i}\n" for i in range(5)))
    _, read, _, _, _ = _tools(tmp_path)

    second = read.run(path="big.txt", offset=4)

    assert second.startswith("line 3\nline 4")
    assert "showing lines 4-5 of 5" in second
    assert "offset=" not in second


def test_read_offset_past_end_is_an_error(tmp_path):
    (tmp_path / "a.txt").write_text("x\n")
    _, read, _, _, _ = _tools(tmp_path)

    assert read.run(path="a.txt", offset=5).startswith("Error: offset 5 is past the end")


def test_overwrite_requires_complete_read(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.fs.MAX_READ_LINES", 3)
    target = tmp_path / "big.txt"
    original = "".join(f"line {i}\n" for i in range(5))
    target.write_text(original)
    _, read, _, write, _ = _tools(tmp_path)

    assert "read big.txt with read_file" in write.run(path="big.txt", content="new")

    read.run(path="big.txt")
    assert "only partially read" in write.run(path="big.txt", content="new")
    assert target.read_text() == original

    read.run(path="big.txt", offset=4)
    assert write.run(path="big.txt", content="new").startswith("Wrote")
    assert target.read_text() == "new"


def test_creating_a_new_file_needs_no_read(tmp_path):
    _, _, edit, write, _ = _tools(tmp_path)

    assert write.run(path="sub/new.txt", content="a\nb\n").startswith("Wrote")
    assert edit.run(path="sub/new.txt", old_text="b", new_text="c") == "Edited sub/new.txt"
    assert (tmp_path / "sub/new.txt").read_text() == "a\nc\n"


def test_delete_requires_read(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("bye")
    _, read, _, _, delete = _tools(tmp_path)

    assert "read a.txt with read_file" in delete.run(path="a.txt")
    assert target.exists()

    read.run(path="a.txt")
    assert delete.run(path="a.txt") == "Deleted a.txt"
    assert not target.exists()


def test_failed_write_verification_reports_error(tmp_path, monkeypatch):
    _, _, _, write, _ = _tools(tmp_path)
    monkeypatch.setattr("quark.tools.fs._verify_written", lambda target, expected: None)

    result = write.run(path="a.txt", content="hello")

    assert "does not contain the requested content" in result


def test_shell_command_forgets_only_the_files_it_changed(tmp_path):
    (tmp_path / "a.txt").write_text("hello\n")
    (tmp_path / "b.txt").write_text("world\n")
    (tmp_path / "c.txt").write_text("gone\n")
    evidence = FileEvidence()
    for name in ("a.txt", "b.txt", "c.txt"):
        ReadFileTool(tmp_path, evidence).run(path=name)

    RunShellTool(tmp_path, confirm=lambda command: True, evidence=evidence, sandbox=False).run(command="cat a.txt")
    assert len(evidence) == 3

    RunShellTool(tmp_path, confirm=lambda command: True, evidence=evidence, sandbox=False).run(
        command="echo more >> b.txt && rm c.txt"
    )
    assert tmp_path / "a.txt" in evidence
    assert tmp_path / "b.txt" not in evidence
    assert tmp_path / "c.txt" not in evidence


def test_refused_shell_command_keeps_evidence(tmp_path):
    (tmp_path / "a.txt").write_text("hello\n")
    evidence = FileEvidence()
    ReadFileTool(tmp_path, evidence).run(path="a.txt")

    RunShellTool(tmp_path, confirm=lambda command: False, evidence=evidence).run(command="true")
    assert len(evidence) == 1


def test_evidence_evicts_oldest_files(tmp_path):
    evidence = FileEvidence(max_files=2)
    read = ReadFileTool(tmp_path, evidence)
    for name in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / name).write_text(name)
        read.run(path=name)

    assert tmp_path / "a.txt" not in evidence
    assert tmp_path / "c.txt" in evidence


def test_registry_shares_evidence_across_tools(tmp_path):
    (tmp_path / "a.txt").write_text("hello\n")
    registry = default_registry(workspace=tmp_path, allow_shell=True, shell_confirm=lambda c: True)

    registry.execute("read_file", {"path": "a.txt"})
    assert registry.execute("edit_file", {"path": "a.txt", "old_text": "hello", "new_text": "bye"}) == "Edited a.txt"

    # A command that leaves the file alone (a test run, say) doesn't make the model read it again.
    registry.execute("run_shell", {"command": "cat a.txt"})
    assert registry.execute("edit_file", {"path": "a.txt", "old_text": "bye", "new_text": "hi"}) == "Edited a.txt"

    # One that changes it does.
    registry.execute("run_shell", {"command": "echo more >> a.txt"})
    result = registry.execute("edit_file", {"path": "a.txt", "old_text": "hi", "new_text": "ho"})
    assert "read a.txt with read_file" in result


def test_progressive_unlocked_tools_share_evidence(tmp_path):
    (tmp_path / "a.txt").write_text("hello\n")
    registry = default_registry(workspace=tmp_path, progressive=True)

    registry.execute("read_file", {"path": "a.txt"})
    registry.execute("request_tools", {"topic": "files"})

    assert registry.execute("edit_file", {"path": "a.txt", "old_text": "hello", "new_text": "bye"}) == "Edited a.txt"
