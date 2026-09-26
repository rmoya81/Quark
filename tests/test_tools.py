from quark.tools import default_registry
from quark.tools.fs import ListDirTool, ReadFileTool, WriteFileTool
from quark.tools.shell import RunShellTool


def test_write_then_read_file(tmp_path):
    target = tmp_path / "hello.txt"

    write_result = WriteFileTool().run(path=str(target), content="hi there")
    assert "Wrote" in write_result
    assert target.read_text() == "hi there"

    read_result = ReadFileTool().run(path=str(target))
    assert read_result == "hi there"


def test_read_file_missing_path_returns_error():
    result = ReadFileTool().run(path="/nonexistent/path/for/quark")
    assert result.startswith("Error")


def test_list_dir(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    (tmp_path / "sub").mkdir()

    output = ListDirTool().run(path=str(tmp_path))

    assert "f a.txt" in output
    assert "d sub" in output


def test_list_dir_empty(tmp_path):
    assert ListDirTool().run(path=str(tmp_path)) == "(empty)"


def test_shell_tool_runs_command():
    output = RunShellTool().run(command="echo hello")
    assert "hello" in output
    assert "[exit code 0]" in output


def test_registry_executes_by_name():
    registry = default_registry()
    result = registry.execute("read_file", {"path": "/nonexistent/path"})
    assert result.startswith("Error")


def test_registry_unknown_tool():
    registry = default_registry()
    result = registry.execute("nope", {})
    assert "unknown tool" in result
