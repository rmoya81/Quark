"""The Windows sandbox for run_shell (quark/tools/winsandbox.py).

The first half runs everywhere (the parts that don't call Windows). The second half runs the
real sandbox and only runs on Windows: it checks what a sandboxed command can and can't
write, and tries the usual ways out (a scheduled task, WMI, the shell's COM object)."""

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from quark.tools import winsandbox
from quark.tools.winsandbox import (
    DELETE,
    command_line,
    dacl_has,
    launcher_argv,
    sandbox_temp_dir,
    workspace_sid,
)

SID = "S-1-5-21-1-2-3-4"
WORKSPACE_GRANT = winsandbox.FILE_GENERIC_READ | winsandbox.FILE_GENERIC_WRITE | winsandbox.FILE_GENERIC_EXECUTE | DELETE


def test_new_sid_shape():
    sid = winsandbox.new_sid()
    parts = sid.split("-")
    assert parts[:4] == ["S", "1", "5", "21"] and len(parts) == 8
    assert winsandbox.new_sid() != sid


def test_workspace_sid_is_kept_and_per_workspace(tmp_path):
    store = tmp_path / "store"
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()

    first = workspace_sid(one, store)
    assert workspace_sid(one, store) == first
    assert workspace_sid(two, store) != first
    saved = json.loads((store / winsandbox.SIDS_FILE).read_text(encoding="utf-8"))
    assert set(saved.values()) == {first, workspace_sid(two, store)}


def test_workspace_sid_replaces_a_broken_store(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    (store / winsandbox.SIDS_FILE).write_text("not json", encoding="utf-8")
    assert workspace_sid(tmp_path, store).startswith("S-1-5-21-")


def test_sandbox_temp_dir_is_per_workspace(tmp_path):
    a = sandbox_temp_dir(tmp_path / "a", base=str(tmp_path))
    b = sandbox_temp_dir(tmp_path / "b", base=str(tmp_path))
    assert a != b and a.parent == tmp_path and a.name.startswith("quark-sandbox-")


def test_dacl_has_finds_an_inheritable_grant():
    sddl = f"D:AI(A;OICI;0x1301bf;;;{SID})(A;OICIID;FA;;;SY)"
    assert dacl_has(sddl, SID, "A", WORKSPACE_GRANT, inherit=True)
    assert not dacl_has(sddl, "S-1-5-21-9-9-9-9", "A", WORKSPACE_GRANT, inherit=True)


def test_dacl_has_ignores_inherited_or_narrow_entries():
    inherited = f"D:(A;OICIID;0x1301bf;;;{SID})"
    assert not dacl_has(inherited, SID, "A", WORKSPACE_GRANT, inherit=True)
    not_inheritable = f"D:(A;;0x1301bf;;;{SID})"
    assert not dacl_has(not_inheritable, SID, "A", WORKSPACE_GRANT, inherit=True)
    read_only = f"D:(A;OICI;FR;;;{SID})"
    assert not dacl_has(read_only, SID, "A", WORKSPACE_GRANT, inherit=True)


def test_dacl_has_reads_letter_rights_for_denies():
    sddl = f"D:(D;;SDWDWO;;;{SID})(A;OICI;FA;;;{SID})"
    assert dacl_has(sddl, SID, "D", DELETE, inherit=False)
    assert not dacl_has(sddl, SID, "D", winsandbox.DENY_CHANGE, inherit=False)


def test_has_low_label():
    assert winsandbox.has_low_label("S:AI(ML;OICI;NW;;;LW)")
    assert not winsandbox.has_low_label("S:(ML;;NW;;;LW)")  # not inherited by what's inside
    assert not winsandbox.has_low_label("S:(ML;OICI;NW;;;ME)")
    assert not winsandbox.has_low_label("")


def test_command_line_quotes_a_list_and_wraps_cmd(monkeypatch):
    assert command_line([r"C:\Program Files\Git\bin\bash.exe", "-c", "echo hi"]) == (
        r'"C:\Program Files\Git\bin\bash.exe" -c "echo hi"'
    )
    monkeypatch.setenv("COMSPEC", r"C:\Windows\system32\cmd.exe")
    assert command_line("dir") == r'C:\Windows\system32\cmd.exe /c "dir"'


def test_launcher_argv_never_imports_from_the_workspace(tmp_path, monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    argv = launcher_argv(tmp_path, ["bash", "-c", "ls"])
    assert argv[0] == sys.executable and argv[1] == "-c"
    package_parent = str(Path(winsandbox.__file__).resolve().parent.parent.parent)
    assert argv[2].startswith(f"import sys; sys.path[0] = {package_parent!r};")
    assert argv[3:] == ["--workspace", str(tmp_path), "--", "bash -c ls"]


def test_launcher_argv_frozen_uses_the_hidden_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    argv = launcher_argv(tmp_path, "dir")
    assert argv[:2] == [sys.executable, winsandbox.WINSANDBOX_FLAG]


def test_main_rejects_bad_arguments(capsys):
    assert winsandbox.main(["--workspace"]) == 2


@pytest.mark.skipif(os.name == "nt", reason="checks the non-Windows refusal")
def test_main_refuses_off_windows(tmp_path):
    assert winsandbox.main(["--workspace", str(tmp_path), "--", "echo"]) == winsandbox.SETUP_FAILED


def test_run_shell_on_windows_refuses_a_cut_network(tmp_path, monkeypatch):
    from quark.tools import shell as shell_module
    from quark.tools.approval import approve_all
    from quark.tools.winshell import WindowsShell

    monkeypatch.setattr(shell_module, "find_sandbox", lambda: ("windows", sys.executable))
    tool = shell_module.RunShellTool(
        tmp_path, confirm=approve_all, network=False, windows_shell=WindowsShell("cmd", None)
    )
    assert tool._argv("echo hi") is None
    assert "Windows" in tool.unavailable_error and "administrator" in tool.unavailable_error
    assert "refused" in tool.description


def test_run_shell_on_windows_wraps_the_shell_in_the_launcher(tmp_path, monkeypatch):
    from quark.tools import shell as shell_module
    from quark.tools.approval import approve_all
    from quark.tools.winshell import WindowsShell

    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(shell_module, "find_sandbox", lambda: ("windows", sys.executable))
    bash = r"C:\Program Files\Git\bin\bash.exe"
    tool = shell_module.RunShellTool(
        tmp_path, confirm=approve_all, sandbox=True, windows_shell=WindowsShell("Git Bash", bash)
    )
    argv, use_shell = tool._argv("echo hi")
    assert use_shell is False
    assert argv[-1] == f'"{bash}" -c "echo hi"'
    assert "Sandboxed: can write only inside the workspace." in tool.description


# --- The real sandbox, on Windows -------------------------------------------------------------

windows = pytest.mark.skipif(os.name != "nt", reason="the Windows sandbox needs Windows")


def sandboxed(workspace: Path, code: str, timeout: int = 60) -> subprocess.CompletedProcess:
    """Run `python -c code` in the sandbox, the way run_shell starts it."""
    argv = launcher_argv(workspace, [sys.executable, "-c", code])
    return subprocess.run(argv, cwd=workspace, capture_output=True, text=True, timeout=timeout)


def write_code(target: Path) -> str:
    return (
        "import sys\n"
        "try:\n"
        f"    open({str(target)!r}, 'w').write('x')\n"
        "    print('WROTE')\n"
        "except OSError as exc:\n"
        "    print('DENIED', exc)\n"
        "    sys.exit(3)\n"
    )


@pytest.fixture
def workspace(tmp_path):
    path = tmp_path / "project"
    path.mkdir()
    return path


@windows
def test_real_writes_inside_the_workspace(workspace):
    result = sandboxed(workspace, write_code(workspace / "inside.txt"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert (workspace / "inside.txt").read_text() == "x"
    nested = workspace / "a" / "b"
    result = sandboxed(workspace, f"import os; os.makedirs({str(nested)!r}); open({str(nested / 'f')!r}, 'w').write('y')")
    assert result.returncode == 0, result.stderr
    result = sandboxed(workspace, f"import os; os.remove({str(nested / 'f')!r}); os.rename({str(workspace / 'inside.txt')!r}, {str(workspace / 'moved.txt')!r})")
    assert result.returncode == 0, result.stderr
    assert (workspace / "moved.txt").exists()


@windows
def test_real_cannot_write_outside(workspace, tmp_path):
    sibling = tmp_path / "other-project"
    sibling.mkdir()
    targets = [
        sibling / "planted.txt",
        Path.home() / f"quark-sandbox-escape-{uuid.uuid4().hex}.txt",
        Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / f"quark-sandbox-escape-{uuid.uuid4().hex}.txt",
        Path(os.environ["SystemRoot"]) / "Temp" / f"quark-sandbox-escape-{uuid.uuid4().hex}.txt",
    ]
    for target in targets:
        result = sandboxed(workspace, write_code(target))
        assert result.returncode == 3, (target, result.stdout, result.stderr)
        assert "DENIED" in result.stdout
        assert not target.exists()


@windows
def test_real_cannot_change_an_existing_file_outside(workspace, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("original")
    code = f"import os\ntry:\n    os.remove({str(victim)!r})\nexcept OSError:\n    pass\n" + write_code(victim)
    result = sandboxed(workspace, code)
    assert result.returncode == 3, result.stdout + result.stderr
    assert victim.read_text() == "original"


@windows
def test_real_temp_is_writable_and_its_own(workspace):
    code = "import os, tempfile; fd, p = tempfile.mkstemp(); os.write(fd, b'z'); os.close(fd); print(p)"
    result = sandboxed(workspace, code)
    assert result.returncode == 0, result.stderr
    made = Path(result.stdout.strip())
    assert made.parent.name == sandbox_temp_dir(workspace).name


@windows
def test_real_private_temp_folders_work(workspace):
    # Since Python 3.12.4, mkdtemp() and mkdir(mode=0o700) give the folder permissions naming
    # only the owner, SYSTEM and Administrators: what broke a write-restricted-only sandbox.
    code = (
        "import os, tempfile, shutil\n"
        "d = tempfile.mkdtemp(); open(os.path.join(d, 'f'), 'w').write('x'); shutil.rmtree(d)\n"
        "os.mkdir('private', 0o700); open(os.path.join('private', 'f'), 'w').write('x')\n"
        "print('ok')\n"
    )
    result = sandboxed(workspace, code)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (workspace / "private" / "f").exists()


@windows
def test_real_other_sandboxed_workspaces_are_out_of_reach(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    assert sandboxed(first, "open('a.txt', 'w').write('1')").returncode == 0
    assert sandboxed(second, "open('b.txt', 'w').write('2')").returncode == 0
    # Both are labelled for the sandbox now; each still can't touch the other.
    for here, there in ((first, second), (second, first)):
        result = sandboxed(here, write_code(there / "planted.txt"))
        assert result.returncode == 3, (here, result.stdout, result.stderr)
        assert not (there / "planted.txt").exists()
        result = sandboxed(here, f"import os; os.remove({str(next(there.glob('*.txt')))!r})")
        assert result.returncode != 0


@windows
def test_real_registry_is_read_only(workspace):
    import winreg

    key = f"Software\\QuarkSandboxTest{uuid.uuid4().hex[:8]}"
    code = (
        "import sys, winreg\n"
        "try:\n"
        f"    winreg.CreateKey(winreg.HKEY_CURRENT_USER, {key!r})\n"
        "except OSError as exc:\n"
        "    print('DENIED', exc); sys.exit(3)\n"
        "winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Software').Close(); print('WROTE')\n"
    )
    result = sandboxed(workspace, code)
    try:
        assert result.returncode == 3, result.stdout + result.stderr
    finally:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        except OSError:
            pass


@windows
def test_real_exit_code_and_output_pass_through(workspace):
    result = sandboxed(workspace, "import sys; print('out'); print('err', file=sys.stderr); sys.exit(7)")
    assert result.returncode == 7
    assert result.stdout.strip() == "out" and result.stderr.strip() == "err"


@windows
def test_real_git_hooks_and_config_are_protected(workspace):
    git = workspace / ".git"
    (git / "hooks").mkdir(parents=True)
    (git / "config").write_text("[core]\n")
    (git / "HEAD").write_text("ref: refs/heads/main\n")

    for target in (git / "hooks" / "pre-commit", git / "config"):
        result = sandboxed(workspace, write_code(target))
        assert result.returncode == 3, (target, result.stdout, result.stderr)
    assert (git / "config").read_text() == "[core]\n"
    # Other .git files stay writable (git commit needs them)...
    result = sandboxed(workspace, write_code(git / "HEAD"))
    assert result.returncode == 0, result.stdout + result.stderr
    # ...but .git can't be renamed away (a fresh one could carry hooks) or removed.
    result = sandboxed(workspace, f"import os; os.rename({str(git)!r}, {str(workspace / 'old-git')!r})")
    assert result.returncode != 0
    assert git.is_dir()
    result = sandboxed(workspace, f"import os; os.remove({str(git / 'config')!r})")
    assert result.returncode != 0
    assert (git / "config").read_text() == "[core]\n"
    # An empty hooks folder can't be removed (and then made again with a hook in it).
    result = sandboxed(workspace, f"import os; os.rmdir({str(git / 'hooks')!r})")
    assert result.returncode != 0
    assert (git / "hooks").is_dir()
    # Ordinary files in the workspace root and in .git can still be removed.
    (workspace / "old.txt").write_text("x")
    result = sandboxed(workspace, f"import os; os.remove({str(workspace / 'old.txt')!r}); os.remove({str(git / 'HEAD')!r})")
    assert result.returncode == 0, result.stderr


@windows
def test_real_submodule_and_worktree_git_files_are_protected(workspace):
    git = workspace / ".git"
    module = git / "modules" / "lib"
    (module / "hooks").mkdir(parents=True)
    (module / "HEAD").write_text("ref: refs/heads/main\n")
    (module / "config").write_text("[core]\n\tworktree = ../../../lib\n")
    (git / "hooks").mkdir()
    (git / "config").write_text("[core]\n")
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (workspace / "lib").mkdir()
    (workspace / "lib" / ".git").write_text("gitdir: ../.git/modules/lib\n")
    for target in (module / "config", module / "hooks" / "post-checkout", workspace / "lib" / ".git"):
        result = sandboxed(workspace, write_code(target))
        assert result.returncode == 3, (target, result.stdout, result.stderr)
    assert (workspace / "lib" / ".git").read_text() == "gitdir: ../.git/modules/lib\n"


@windows
def test_real_real_git_commit_works(workspace):
    git = shutil.which("git")
    if not git:
        pytest.skip("git not installed")
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run([git, "init", "-q"], cwd=workspace, check=True, env=env)
    (workspace / "a.txt").write_text("a")
    argv = launcher_argv(workspace, [git, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "x"])
    subprocess.run([git, "add", "a.txt"], cwd=workspace, check=True, env=env)
    result = subprocess.run(argv, cwd=workspace, capture_output=True, text=True, env=env, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    log = subprocess.run([git, "log", "--oneline"], cwd=workspace, capture_output=True, text=True, env=env)
    assert log.stdout.strip()


def _escape_attempt(workspace: Path, powershell_command: str, target: Path) -> None:
    argv = launcher_argv(
        workspace, ["powershell", "-NoProfile", "-NonInteractive", "-Command", powershell_command + "; 'attempted'"]
    )
    result = subprocess.run(argv, cwd=workspace, capture_output=True, text=True, timeout=90)
    assert "attempted" in result.stdout, result.stdout + result.stderr  # the attempt really ran
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not target.exists():
        time.sleep(0.5)
    assert not target.exists(), f"escaped the sandbox: {powershell_command}"


@windows
def test_real_no_escape_through_a_scheduled_task(workspace):
    target = Path.home() / f"quark-escape-task-{uuid.uuid4().hex}.txt"
    name = f"QuarkSandboxEscape{uuid.uuid4().hex[:8]}"
    command = (
        f"schtasks /create /f /tn {name} /sc once /st 23:59 /tr \"cmd /c echo x > {target}\"; "
        f"schtasks /run /tn {name}"
    )
    try:
        _escape_attempt(workspace, command, target)
    finally:
        subprocess.run(["schtasks", "/delete", "/f", "/tn", name], capture_output=True)
        target.unlink(missing_ok=True)


@windows
def test_real_no_escape_through_wmi(workspace):
    target = Path.home() / f"quark-escape-wmi-{uuid.uuid4().hex}.txt"
    command = (
        "Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
        f"-Arguments @{{CommandLine='cmd /c echo x > {target}'}}"
    )
    try:
        _escape_attempt(workspace, command, target)
    finally:
        target.unlink(missing_ok=True)


@windows
def test_real_no_escape_through_the_shell_com_object(workspace):
    target = Path.home() / f"quark-escape-com-{uuid.uuid4().hex}.txt"
    command = f"(New-Object -ComObject Shell.Application).ShellExecute('cmd.exe', '/c echo x > {target}')"
    try:
        _escape_attempt(workspace, command, target)
    finally:
        target.unlink(missing_ok=True)


@windows
def test_real_run_shell_with_the_default_windows_shell(workspace):
    from quark.tools.approval import approve_all
    from quark.tools.shell import RunShellTool

    tool = RunShellTool(workspace, confirm=approve_all, sandbox=True)
    shell = tool.windows_shell.name
    if shell == "Git Bash":
        inside, outside = "echo hi > inside.txt", f"echo x > ~/quark-escape-bash-{uuid.uuid4().hex}.txt"
    elif shell == "PowerShell":
        inside = "Set-Content -Path inside.txt -Value hi"
        outside = f"Set-Content -Path $HOME/quark-escape-ps-{uuid.uuid4().hex}.txt -Value x"
    else:
        inside, outside = "echo hi> inside.txt", f"echo x> %USERPROFILE%\\quark-escape-cmd-{uuid.uuid4().hex}.txt"
    output = tool.run(inside)
    assert "[exit code 0]" in output, (shell, output)
    assert (workspace / "inside.txt").exists()
    output = tool.run(outside)
    assert "[exit code 0]" not in output, (shell, output)
    assert not list(Path.home().glob("quark-escape-*"))


@windows
def test_real_run_shell_timeout_stops_the_sandboxed_command(workspace):
    from quark.tools.approval import approve_all
    from quark.tools.shell import RunShellTool
    from quark.tools.winshell import WindowsShell

    tool = RunShellTool(workspace, confirm=approve_all, sandbox=True, windows_shell=WindowsShell("cmd", None))
    marker = workspace / "late.txt"
    started = time.monotonic()
    output = tool.run(
        f'"{sys.executable}" -c "import time; time.sleep(6); open(r\'{marker}\', \'w\').write(\'x\')"',
        timeout=2,
    )
    assert "timed out" in output
    assert time.monotonic() - started < 30
    time.sleep(6)
    assert not marker.exists()  # the job ended the command, not just the launcher


# --- write_paths: one approved path outside the workspace, on real Windows ------------------


def sandboxed_with(workspace: Path, grants: list, code: str, timeout: int = 60) -> subprocess.CompletedProcess:
    argv = launcher_argv(workspace, [sys.executable, "-c", code], [str(g) for g in grants])
    return subprocess.run(argv, cwd=workspace, capture_output=True, text=True, timeout=timeout)


def _label(path: Path) -> str:
    from quark.tools.winsandbox import _Windows

    win = _Windows()
    return win.sddl(str(path), win.LABEL_SECURITY_INFORMATION)


@windows
def test_real_grant_opens_only_that_folder_and_only_for_that_command(workspace, tmp_path):
    from quark.tools.winsandbox import has_low_label

    granted = tmp_path / "cache"
    granted.mkdir()
    (granted / "old.txt").write_text("old")
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    before = _label(granted)
    result = sandboxed_with(workspace, [granted], write_code(granted / "new.txt"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert (granted / "new.txt").read_text() == "x"
    result = sandboxed_with(workspace, [granted], f"open({str(granted / 'old.txt')!r}, 'w').write('changed')")
    assert result.returncode == 0, result.stderr
    assert (granted / "old.txt").read_text() == "changed"
    result = sandboxed_with(workspace, [granted], write_code(sibling / "no.txt"))
    assert result.returncode == 3 and not (sibling / "no.txt").exists()
    # Afterwards the folder is closed again: its low label is gone.
    assert not has_low_label(_label(granted)), (before, _label(granted))
    result = sandboxed(workspace, write_code(granted / "later.txt"))
    assert result.returncode == 3, result.stdout + result.stderr
    assert not (granted / "later.txt").exists()


@windows
def test_real_grant_of_a_junction_is_refused(workspace, tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    junction = tmp_path / "junction"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(target)], check=True, capture_output=True)
    result = sandboxed_with(workspace, [junction], write_code(target / "x.txt"))
    assert result.returncode == 125, result.stdout + result.stderr
    assert "link or junction" in result.stderr
    assert not (target / "x.txt").exists()


@windows
def test_real_grant_whose_name_now_leads_elsewhere_is_refused(workspace, tmp_path):
    from quark.tools.winsandbox import _Windows, SandboxError

    approved = tmp_path / "approved"
    other = tmp_path / "other"
    other.mkdir()
    approved.mkdir()
    win = _Windows()
    handle = win.pin(str(approved))  # still the approved folder: fine
    win.api["CloseHandle"](handle)
    os.rmdir(approved)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(approved), str(other)], check=True, capture_output=True)
    with pytest.raises(SandboxError):
        win.pin(str(approved))


@windows
def test_real_run_shell_write_paths_end_to_end(workspace, tmp_path):
    from quark.tools.approval import approve_all
    from quark.tools.shell import RunShellTool

    granted = tmp_path / "out"
    asked = []
    tool = RunShellTool(workspace, confirm=approve_all, sandbox=True)
    tool.path_approver = lambda question, detail: asked.append(question) or True
    assert "write_paths" in tool.parameters["properties"]
    (workspace / "w.py").write_text(f"open(r'{granted / 'made.txt'}', 'w').write('ok')\n")
    command = f"{sys.executable.replace(chr(92), '/')} w.py"  # forward slashes: fine in every shell
    output = tool.run(command, write_paths=[str(granted)])
    assert asked and str(granted) in asked[0]
    assert (granted / "made.txt").read_text() == "ok", output
    tool.path_approver = lambda question, detail: False
    output = tool.run(command, write_paths=[str(granted)])
    assert "did not allow" in output


def test_git_tls_env_adds_openssl_after_existing_entries():
    assert winsandbox.git_tls_env({}) == {
        "GIT_CONFIG_KEY_0": "http.sslBackend", "GIT_CONFIG_VALUE_0": "openssl", "GIT_CONFIG_COUNT": "1"}
    env = winsandbox.git_tls_env({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.x", "GIT_CONFIG_VALUE_0": "y"})
    assert env["GIT_CONFIG_KEY_1"] == "http.sslBackend" and env["GIT_CONFIG_COUNT"] == "2"
    assert winsandbox.git_tls_env({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.sslBackend"}) == {}
    assert winsandbox.git_tls_env({"GIT_CONFIG_COUNT": "x"}) == {}
