import os
import shutil

import pytest

from quark.tools.shell import RunShellTool
from quark.tools.winshell import WindowsShell, find_git_bash, find_windows_shell

windows_only = pytest.mark.skipif(os.name != "nt", reason="needs a real Windows shell")

PROGRAM_FILES_BASH = "C:\\Program Files\\Git\\bin\\bash.exe"


def _which(found: dict[str, str]):
    return lambda name: found.get(name)


def _files(*paths: str):
    return lambda path: path in paths


def test_git_bash_found_in_program_files():
    found = find_git_bash({"ProgramFiles": "C:\\Program Files"}, _which({}), _files(PROGRAM_FILES_BASH))
    assert found == PROGRAM_FILES_BASH


def test_git_bash_found_next_to_git_on_path():
    bash = "D:\\Tools\\Git\\bin\\bash.exe"
    for git in ("D:\\Tools\\Git\\cmd\\git.exe", "D:\\Tools\\Git\\mingw64\\bin\\git.exe"):
        assert find_git_bash({}, _which({"git": git}), _files(bash)) == bash


def test_git_bash_found_in_per_user_install():
    bash = "C:\\Users\\ana\\AppData\\Local\\Programs\\Git\\bin\\bash.exe"
    environ = {"LOCALAPPDATA": "C:\\Users\\ana\\AppData\\Local"}
    assert find_git_bash(environ, _which({}), _files(bash)) == bash


@pytest.mark.parametrize(
    "wsl_bash",
    ["C:\\Windows\\System32\\bash.exe", "C:\\Users\\ana\\AppData\\Local\\Microsoft\\WindowsApps\\bash.exe"],
)
def test_wsl_bash_launcher_is_never_picked(wsl_bash):
    assert find_git_bash({}, _which({"bash": wsl_bash}), _files(wsl_bash)) is None


def test_other_bash_on_path_is_used():
    msys = "C:\\msys64\\usr\\bin\\bash.exe"
    assert find_git_bash({}, _which({"bash": msys}), _files(msys)) == msys


def test_falls_back_to_powershell_then_cmd():
    pwsh = "C:\\Program Files\\PowerShell\\7\\pwsh.exe"
    powershell = "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"
    assert find_windows_shell({}, _which({"pwsh": pwsh, "powershell": powershell}), _files()) == WindowsShell(
        "PowerShell", pwsh
    )
    assert find_windows_shell({}, _which({"powershell": powershell}), _files()).path == powershell
    assert find_windows_shell({}, _which({}), _files()).name == "cmd"


def test_shell_argv_and_description():
    bash = WindowsShell("Git Bash", "bash.exe")
    assert bash.argv("ls -la") == ["bash.exe", "-c", "ls -la"]
    assert "bash syntax" in bash.description

    powershell = WindowsShell("PowerShell", "pwsh.exe")
    argv = powershell.argv("Get-ChildItem")
    assert argv[0] == "pwsh.exe" and "-NoProfile" in argv and argv[-1].endswith("Get-ChildItem")
    assert "PowerShell syntax" in powershell.description

    assert WindowsShell("cmd", None).argv("dir") == "dir"


def test_run_shell_tells_the_model_which_shell_it_gets(tmp_path):
    tool = RunShellTool(tmp_path, confirm=lambda c: True, windows_shell=WindowsShell("PowerShell", "pwsh.exe"))
    assert "PowerShell syntax" in tool.description
    assert tool._argv("Get-Date") == (WindowsShell("PowerShell", "pwsh.exe").argv("Get-Date"), False)


@pytest.mark.skipif(os.name == "nt", reason="POSIX default")
def test_posix_keeps_the_system_shell(tmp_path):
    tool = RunShellTool(tmp_path, confirm=lambda c: True)
    assert tool.windows_shell is None
    assert tool._argv("echo hi") == ("echo hi", True)


@windows_only
def test_windows_prefers_git_bash_when_installed(tmp_path):
    tool = RunShellTool(tmp_path, confirm=lambda c: True)
    if find_git_bash() is None:
        pytest.skip("Git Bash isn't installed on this machine")
    assert tool.windows_shell.name == "Git Bash"
    result = tool.run(command="echo $((1 + 2)) && pwd")
    assert result.startswith("3") and result.endswith("[exit code 0]")


@windows_only
def test_windows_powershell_runs_commands(tmp_path):
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    tool = RunShellTool(tmp_path, confirm=lambda c: True, windows_shell=WindowsShell("PowerShell", powershell))

    result = tool.run(command="Write-Output (1 + 2); Write-Output 'año'; exit 3")

    assert "3" in result and "año" in result and result.endswith("[exit code 3]")
