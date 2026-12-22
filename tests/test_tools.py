import pytest

from quark.tools import default_registry
from quark.tools.evidence import FileEvidence
from quark.tools.fs import DeleteFileTool, EditFileTool, ListDirTool, ReadFileTool, WriteFileTool
from quark.tools.shell import RunShellTool
from quark.tools.workspace import WorkspaceError, resolve_within


def test_shell_tool_runs_command(tmp_path):
    output = RunShellTool(tmp_path, confirm=lambda command: True).run(command="echo hello")
    assert "hello" in output
    assert "[exit code 0]" in output


def test_shell_tool_runs_in_workspace_cwd(tmp_path):
    (tmp_path / "marker.txt").write_text("here")

    output = RunShellTool(tmp_path, confirm=lambda command: True).run(command="ls")

    assert "marker.txt" in output


def test_shell_tool_rejects_when_not_a_tty(tmp_path, monkeypatch):
    # Nobody can answer the approval prompt without a tty, so ask mode must refuse.
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)

    output = RunShellTool(tmp_path).run(command="touch made.txt")

    assert output.startswith("Error: command rejected")
    assert not (tmp_path / "made.txt").exists()


def test_shell_auto_mode_runs_without_asking(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    registry = default_registry(workspace=tmp_path, allow_shell=True, shell_auto=True)

    output = registry.execute("run_shell", {"command": "echo hello"})

    assert "hello" in output
    assert "approval" not in registry.get("run_shell").description


def test_shell_tool_runs_when_confirm_approves(tmp_path):
    calls = []

    def confirm(command: str) -> bool:
        calls.append(command)
        return True

    output = RunShellTool(tmp_path, confirm=confirm).run(command="echo hello")

    assert "hello" in output
    assert calls == ["echo hello"]


def test_shell_tool_rejects_when_confirm_denies(tmp_path):
    output = RunShellTool(tmp_path, confirm=lambda command: False).run(command="echo hello")

    assert output == "Error: command rejected by user: echo hello"


def test_shell_tool_does_not_run_rejected_command(tmp_path):
    RunShellTool(tmp_path, confirm=lambda command: False).run(
        command="touch should_not_exist.txt"
    )

    assert not (tmp_path / "should_not_exist.txt").exists()


def test_shell_tool_asks_before_each_command(tmp_path):
    calls = []

    def confirm(command: str) -> bool:
        calls.append(command)
        return True

    tool = RunShellTool(tmp_path, confirm=confirm)
    tool.run(command="echo one")
    tool.run(command="echo two")

    assert calls == ["echo one", "echo two"]


def test_shell_tool_sandbox_runs_command_when_sandbox_available(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: ("bwrap", "/usr/bin/bwrap"))
    calls = []
    monkeypatch.setattr(
        "quark.tools.shell.sandbox_argv",
        lambda sandbox, command, workspace, network: calls.append((sandbox, command, workspace, network))
        or ["echo", "sandboxed"],
    )

    output = RunShellTool(tmp_path, confirm=lambda command: True, sandbox=True).run(command="echo hello")

    assert "sandboxed" in output
    assert calls == [(("bwrap", "/usr/bin/bwrap"), "echo hello", tmp_path, True)]


def test_shell_tool_sandbox_falls_back_when_no_sandbox(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: None)

    tool = RunShellTool(tmp_path, confirm=lambda command: True, sandbox=True)
    output = tool.run(command="echo hello")

    assert "hello" in output
    assert "bwrap" in capsys.readouterr().err
    assert tool._warned_sandbox_unavailable is True


def test_shell_tool_sandbox_warns_only_once(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: None)
    tool = RunShellTool(tmp_path, confirm=lambda command: True, sandbox=True)

    tool.run(command="echo one")
    tool.run(command="echo two")

    assert capsys.readouterr().err.count("bwrap") == 1


def test_shell_tool_sandbox_off_ignores_sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: ("bwrap", "/usr/bin/bwrap"))

    output = RunShellTool(tmp_path, confirm=lambda command: True).run(command="echo hello")

    assert "hello" in output


def test_shell_tool_network_off_implies_sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: ("seatbelt", "/usr/bin/sandbox-exec"))
    calls = []
    monkeypatch.setattr(
        "quark.tools.shell.sandbox_argv",
        lambda sandbox, command, workspace, network: calls.append(network) or ["echo", "sandboxed"],
    )

    tool = RunShellTool(tmp_path, confirm=lambda command: True, network=False)
    output = tool.run(command="curl example.com")

    assert "sandboxed" in output
    assert calls == [False]
    assert "No network access." in tool.description


def test_shell_tool_network_off_refuses_without_sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: None)

    tool = RunShellTool(tmp_path, confirm=lambda command: True, network=False)
    output = tool.run(command="echo ran > ran.txt")

    assert output.startswith("Error: command not run")
    assert "--shell-network" in output
    assert not (tmp_path / "ran.txt").exists()


def test_write_then_read_file(tmp_path):
    write_result = WriteFileTool(tmp_path).run(path="hello.txt", content="hi there")
    assert "Wrote" in write_result
    assert (tmp_path / "hello.txt").read_text() == "hi there"

    read_result = ReadFileTool(tmp_path).run(path="hello.txt")
    assert read_result == "hi there"


def test_read_file_missing_path_returns_error(tmp_path):
    result = ReadFileTool(tmp_path).run(path="nonexistent.txt")
    assert result.startswith("Error")


def test_read_file_truncates_long_content(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.fs.MAX_READ_LINES", 3)
    target = tmp_path / "big.txt"
    target.write_text("\n".join(f"line {i}" for i in range(10)))

    result = ReadFileTool(tmp_path).run(path="big.txt")

    assert "line 0" in result
    assert "line 9" not in result
    assert "truncated" in result


def test_edit_file_replaces_unique_text(tmp_path):
    target = tmp_path / "code.py"
    target.write_text("x = 1\ny = 2\n")
    evidence = FileEvidence()
    ReadFileTool(tmp_path, evidence).run(path="code.py")

    result = EditFileTool(tmp_path, evidence).run(path="code.py", old_text="x = 1", new_text="x = 42")

    assert "Edited" in result
    assert target.read_text() == "x = 42\ny = 2\n"


def test_edit_file_requires_unique_match(tmp_path):
    target = tmp_path / "code.py"
    target.write_text("x = 1\nx = 1\n")
    evidence = FileEvidence()
    ReadFileTool(tmp_path, evidence).run(path="code.py")

    result = EditFileTool(tmp_path, evidence).run(path="code.py", old_text="x = 1", new_text="x = 2")

    assert "must be unique" in result
    assert target.read_text() == "x = 1\nx = 1\n"


def test_edit_file_missing_old_text(tmp_path):
    target = tmp_path / "code.py"
    target.write_text("x = 1\n")
    evidence = FileEvidence()
    ReadFileTool(tmp_path, evidence).run(path="code.py")

    result = EditFileTool(tmp_path, evidence).run(path="code.py", old_text="nope", new_text="x = 2")

    assert "not found" in result


def test_edit_file_applies_several_edits_in_one_call(tmp_path):
    target = tmp_path / "code.py"
    target.write_text("x = 1\ny = 2\nz = 3\n")
    evidence = FileEvidence()
    ReadFileTool(tmp_path, evidence).run(path="code.py")

    result = EditFileTool(tmp_path, evidence).run(
        path="code.py",
        edits=[
            {"old_text": "x = 1", "new_text": "x = 10"},
            {"old_text": "z = 3", "new_text": "z = 30"},
        ],
    )

    assert "2 changes" in result
    assert target.read_text() == "x = 10\ny = 2\nz = 30\n"


def test_edit_file_edits_apply_in_order_against_the_running_text(tmp_path):
    # "START" alone is ambiguous (two matches) until the first edit, applied against
    # already-read context, removes one of them — the second edit only becomes valid
    # against the text as the first edit left it, not the original file.
    target = tmp_path / "code.py"
    target.write_text("A\nSTART\nB\nSTART\nC\n")
    evidence = FileEvidence()
    ReadFileTool(tmp_path, evidence).run(path="code.py")

    result = EditFileTool(tmp_path, evidence).run(
        path="code.py",
        edits=[
            {"old_text": "A\nSTART\n", "new_text": "A\nX\n"},
            {"old_text": "START", "new_text": "Y"},
        ],
    )

    assert "Edited" in result
    assert target.read_text() == "A\nX\nB\nY\nC\n"


def test_edit_file_edits_are_atomic_nothing_written_if_one_fails(tmp_path):
    target = tmp_path / "code.py"
    target.write_text("x = 1\ny = 2\n")
    evidence = FileEvidence()
    ReadFileTool(tmp_path, evidence).run(path="code.py")

    result = EditFileTool(tmp_path, evidence).run(
        path="code.py",
        edits=[
            {"old_text": "x = 1", "new_text": "x = 10"},
            {"old_text": "nope", "new_text": "whatever"},
        ],
    )

    assert "not found" in result
    assert "edit 2/2" in result
    assert target.read_text() == "x = 1\ny = 2\n"


def test_edit_file_edits_require_each_old_text_to_already_be_unique(tmp_path):
    target = tmp_path / "code.py"
    target.write_text("x = 1\nx = 1\n")
    evidence = FileEvidence()
    ReadFileTool(tmp_path, evidence).run(path="code.py")

    result = EditFileTool(tmp_path, evidence).run(
        path="code.py", edits=[{"old_text": "x = 1", "new_text": "x = 2"}]
    )

    assert "must be unique" in result
    assert target.read_text() == "x = 1\nx = 1\n"


def test_edit_file_edits_still_check_evidence_per_edit(tmp_path):
    target = tmp_path / "code.py"
    target.write_text("x = 1\ny = 2\n")
    evidence = FileEvidence()
    # Only read the first line, so "y = 2" hasn't been seen.
    ReadFileTool(tmp_path, evidence).run(path="code.py", offset=1, limit=1)

    result = EditFileTool(tmp_path, evidence).run(
        path="code.py",
        edits=[
            {"old_text": "x = 1", "new_text": "x = 10"},
            {"old_text": "y = 2", "new_text": "y = 20"},
        ],
    )

    assert "not in the part of" in result
    assert target.read_text() == "x = 1\ny = 2\n"


def test_edit_file_applies_a_pair_then_edits_and_writes_nothing_if_one_fails(tmp_path):
    target = tmp_path / "code.py"
    target.write_text("x = 1\n")
    evidence = FileEvidence()
    ReadFileTool(tmp_path, evidence).run(path="code.py")

    result = EditFileTool(tmp_path, evidence).run(
        path="code.py", old_text="x = 1", new_text="x = 2", edits=[{"old_text": "x = 1", "new_text": "x = 3"}]
    )

    # x = 1 -> x = 2 first, then "x = 1" is gone: the whole edit fails and nothing is written.
    assert "not found" in result and "edit 2/2" in result
    assert target.read_text() == "x = 1\n"


def test_edit_file_requires_old_text_or_edits(tmp_path):
    target = tmp_path / "code.py"
    target.write_text("x = 1\n")
    evidence = FileEvidence()
    ReadFileTool(tmp_path, evidence).run(path="code.py")

    result = EditFileTool(tmp_path, evidence).run(path="code.py")

    assert "give either" in result


def test_delete_file(tmp_path):
    target = tmp_path / "gone.txt"
    target.write_text("bye")
    evidence = FileEvidence()
    ReadFileTool(tmp_path, evidence).run(path="gone.txt")

    result = DeleteFileTool(tmp_path, evidence).run(path="gone.txt")

    assert "Deleted" in result
    assert not target.exists()


def test_list_dir(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    (tmp_path / "sub").mkdir()

    output = ListDirTool(tmp_path).run(path=".")

    assert "f a.txt" in output
    assert "d sub" in output


def test_list_dir_empty(tmp_path):
    assert ListDirTool(tmp_path).run(path=".") == "(empty)"


def test_fs_tools_reject_paths_outside_workspace(tmp_path):
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("secret")
    try:
        with pytest.raises(WorkspaceError):
            ReadFileTool(tmp_path).run(path=str(outside))
        with pytest.raises(WorkspaceError):
            ReadFileTool(tmp_path).run(path="../outside.txt")
    finally:
        outside.unlink(missing_ok=True)


def test_resolve_within_follows_symlink_escape(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = workspace / "escape"
    link.symlink_to(outside)

    with pytest.raises(WorkspaceError):
        resolve_within(workspace, "escape/anything.txt")


def test_registry_executes_by_name(tmp_path):
    registry = default_registry(workspace=tmp_path)
    result = registry.execute("read_file", {"path": "nonexistent"})
    assert result.startswith("Error")


def test_registry_unknown_tool(tmp_path):
    registry = default_registry(workspace=tmp_path)
    result = registry.execute("nope", {})
    assert "unknown tool" in result


def test_registry_reports_workspace_escape_as_tool_error(tmp_path):
    registry = default_registry(workspace=tmp_path)
    result = registry.execute("read_file", {"path": "../outside.txt"})
    assert "escapes the workspace" in result


def test_default_registry_excludes_shell_by_default(tmp_path):
    registry = default_registry(workspace=tmp_path)
    assert registry.get("run_shell") is None


def test_default_registry_includes_shell_when_allowed(tmp_path):
    registry = default_registry(workspace=tmp_path, allow_shell=True)
    assert registry.get("run_shell") is not None


def test_default_registry_wires_shell_confirm_through(tmp_path):
    registry = default_registry(
        workspace=tmp_path, allow_shell=True, shell_confirm=lambda command: False
    )

    result = registry.execute("run_shell", {"command": "echo hello"})

    assert result == "Error: command rejected by user: echo hello"


def test_minimal_registry_is_read_only(tmp_path):
    registry = default_registry(workspace=tmp_path, minimal=True)
    assert set(registry._tools.keys()) == {"read_file", "list_dir", "search_files"}


def test_minimal_registry_can_still_include_shell(tmp_path):
    registry = default_registry(workspace=tmp_path, minimal=True, allow_shell=True)
    assert set(registry._tools.keys()) == {"read_file", "list_dir", "search_files", "run_shell"}


def test_progressive_registry_starts_with_only_navigation_and_the_topic_index(tmp_path):
    registry = default_registry(workspace=tmp_path, progressive=True)
    assert set(registry._tools.keys()) == {"read_file", "list_dir", "search_files", "request_tools"}


def test_progressive_registry_index_lists_every_available_topic(tmp_path):
    registry = default_registry(workspace=tmp_path, progressive=True)
    description = registry.get("request_tools").description
    assert "- files:" in description
    assert "- web:" in description
    assert "shell" not in description  # allow_shell=False here, so no shell topic at all


def test_progressive_registry_unlocks_one_topic_at_a_time(tmp_path):
    registry = default_registry(workspace=tmp_path, progressive=True)

    result = registry.execute("request_tools", {"topic": "files"})

    assert "Unlocked (files)" in result
    assert set(registry._tools.keys()) == {
        "read_file",
        "list_dir",
        "search_files",
        "request_tools",
        "write_file",
        "edit_file",
        "delete_file",
        "delete_directory",
    }
    assert "- files:" not in registry.get("request_tools").description
    assert "- web:" in registry.get("request_tools").description

    registry.execute("request_tools", {"topic": "web"})

    assert "web_search" in registry._tools
    assert "request_tools" not in registry._tools  # every topic unlocked, index removes itself


def test_progressive_registry_unknown_topic_does_not_unlock_anything(tmp_path):
    registry = default_registry(workspace=tmp_path, progressive=True)

    result = registry.execute("request_tools", {"topic": "bogus"})

    assert "Unknown topic 'bogus'" in result
    assert set(registry._tools.keys()) == {"read_file", "list_dir", "search_files", "request_tools"}


def test_progressive_registry_keeps_shell_gated_by_allow_shell(tmp_path):
    registry = default_registry(workspace=tmp_path, progressive=True, allow_shell=True)
    assert "- shell:" in registry.get("request_tools").description
    assert "run_shell" not in registry._tools

    registry.execute("request_tools", {"topic": "shell"})

    assert "run_shell" in registry._tools


def test_minimal_takes_precedence_over_progressive(tmp_path):
    registry = default_registry(workspace=tmp_path, minimal=True, progressive=True)
    assert set(registry._tools.keys()) == {"read_file", "list_dir", "search_files"}


def test_read_file_partial_line_character_count_matches_line_length(tmp_path):
    long_line = "x" * 70_000
    (tmp_path / "long.txt").write_text(long_line + "\n")

    result = ReadFileTool(tmp_path).run(path="long.txt")

    assert "of 70000" in result
    assert "of 70001" not in result
    assert "characters 1-65536 of 70000" in result


def test_read_file_partial_line_continuation_reaches_the_exact_end(tmp_path):
    long_line = "x" * 70_000
    (tmp_path / "long.txt").write_text(long_line + "\n")

    first = ReadFileTool(tmp_path).run(path="long.txt")
    assert "column=65537 to continue" in first

    second = ReadFileTool(tmp_path).run(path="long.txt", column=65537)

    assert "characters 65537-70000 of 70000" in second
    assert "column=70001" not in second


def test_edit_file_accepts_edits_sent_as_a_json_string(tmp_path):
    target = tmp_path / "code.py"
    target.write_text("x = 1\ny = 2\n")
    evidence = FileEvidence()
    ReadFileTool(tmp_path, evidence).run(path="code.py")

    result = EditFileTool(tmp_path, evidence).run(
        path="code.py", edits='[{"old_text": "x = 1", "new_text": "x = 3"}, {"old_text": "y = 2", "new_text": "y = 4"}]'
    )

    assert "2 changes" in result
    assert target.read_text() == "x = 3\ny = 4\n"


def test_edit_file_rejects_malformed_edits_clearly(tmp_path):
    target = tmp_path / "code.py"
    target.write_text("x = 1\n")
    evidence = FileEvidence()
    ReadFileTool(tmp_path, evidence).run(path="code.py")
    tool = EditFileTool(tmp_path, evidence)

    for bad in (["x = 1"], [{"old_text": "x = 1"}], "not json", [{"old_text": 1, "new_text": "2"}]):
        assert "edits must be a list" in tool.run(path="code.py", edits=bad)
    assert target.read_text() == "x = 1\n"
