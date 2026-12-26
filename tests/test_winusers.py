"""The stronger Windows sandbox (quark/tools/winusers.py): commands run as accounts of their own.

The first half runs everywhere. The second half creates the real accounts and firewall rule,
so it needs Windows with administrator rights and runs only when QUARK_TEST_WINDOWS_SETUP=1
(the CI's Windows runners, which are administrators): it would otherwise add accounts to the
machine running the tests."""

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from quark.tools import winsandbox, winusers


def test_load_store_needs_both_accounts(tmp_path):
    assert winusers.load_store(tmp_path) is None
    good = {
        "offline": {"name": "QuarkSandboxOff", "sid": "S-1-5-21-1-2-3-1001", "password": "x"},
        "online": {"name": "QuarkSandboxOn", "sid": "S-1-5-21-1-2-3-1002", "password": "y"},
    }
    (tmp_path / winusers.STORE_FILE).write_text(json.dumps(good), encoding="utf-8")
    assert winusers.load_store(tmp_path) == good
    del good["online"]["password"]
    (tmp_path / winusers.STORE_FILE).write_text(json.dumps(good), encoding="utf-8")
    assert winusers.load_store(tmp_path) is None
    (tmp_path / winusers.STORE_FILE).write_text("{broken", encoding="utf-8")
    assert winusers.load_store(tmp_path) is None


def test_account_for_uses_the_offline_one_unless_the_network_is_on():
    store = {"offline": {"name": "off"}, "online": {"name": "on"}}
    assert winusers.account_for(store, "on")["name"] == "on"
    assert winusers.account_for(store, "off")["name"] == "off"
    assert winusers.account_for(store, "proxy:3128")["name"] == "off"


def test_new_password_is_long_and_random():
    one, two = winusers.new_password(), winusers.new_password()
    assert one != two and len(one) >= 30


def test_sandbox_environment_drops_the_profile_variables():
    env = winusers.sandbox_environment(
        {"PATH": "C:\\bin", "USERPROFILE": "C:\\Users\\me", "AppData": "C:\\Users\\me\\AppData\\Roaming",
         "TEMP": "C:\\Users\\me\\Temp", "OneDrive": "C:\\Users\\me\\OneDrive", "LANG": "es",
         "_PYI_APPLICATION_HOME_DIR": "C:\\Users\\me\\Temp\\_MEI1", "_MEIPASS2": "x"},
        "C:\\sandbox-temp",
        {"HTTPS_PROXY": "http://127.0.0.1:1"},
    )
    assert env == {
        "PATH": "C:\\bin", "LANG": "es", "TEMP": "C:\\sandbox-temp", "TMP": "C:\\sandbox-temp",
        "HTTPS_PROXY": "http://127.0.0.1:1", "PYINSTALLER_RESET_ENVIRONMENT": "1",
    }


def test_sandbox_environment_points_rust_at_your_toolchain(tmp_path):
    (tmp_path / ".rustup").mkdir()
    (tmp_path / ".cargo").mkdir()
    env = winusers.sandbox_environment({"USERPROFILE": str(tmp_path)}, "T")
    assert env["RUSTUP_HOME"] == str(tmp_path / ".rustup") and env["CARGO_HOME"] == str(tmp_path / ".cargo")
    env = winusers.sandbox_environment({"USERPROFILE": str(tmp_path), "CARGO_HOME": "D:\\cargo"}, "T")
    assert env["CARGO_HOME"] == "D:\\cargo"
    assert str(tmp_path / ".rustup") in winusers.read_paths({"PATH": ""}, str(tmp_path))


def test_environment_block_is_sorted_and_nul_terminated():
    block = winusers.environment_block({"b": "2", "A": "1", "=C:": "C:\\"})
    assert block == "=C:=C:\\\0A=1\0b=2\0\0"


def test_read_paths_keeps_only_home_folders_and_quarks_own(tmp_path):
    home = tmp_path / "home"
    tools = home / "AppData" / "Local" / "Programs" / "tool"
    tools.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (home / ".gitconfig").write_text("[user]\n")
    found = winusers.read_paths({"PATH": os.pathsep.join([str(tools), str(elsewhere), str(home)])}, home=str(home))
    assert str(tools) in found
    assert str(home / ".gitconfig") in found
    assert str(elsewhere) not in found
    assert str(home) not in found  # never the whole home folder
    package_parent = str(Path(winusers.__file__).resolve().parent.parent.parent)
    assert os.path.abspath(package_parent) in found


def test_launcher_argv_passes_the_network(tmp_path, monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    argv = winsandbox.launcher_argv(tmp_path, ["cmd"], network="proxy:3128")
    assert argv[-4:] == ["--network", "proxy:3128", "--", "cmd"]
    assert "--network" not in winsandbox.launcher_argv(tmp_path, ["cmd"])


def test_parse_args_reads_the_network(tmp_path):
    assert winsandbox.parse_args(["--workspace", str(tmp_path), "--network", "off", "--", "x"])[3] == "off"
    assert winsandbox.parse_args(["--workspace", str(tmp_path), "--network", "proxy:8080", "--", "x"])[3] == "proxy:8080"
    with pytest.raises(ValueError):
        winsandbox.parse_args(["--workspace", str(tmp_path), "--network", "anything", "--", "x"])


def test_parse_stage2_checks_its_arguments(tmp_path):
    assert winsandbox.parse_stage2(["--workspace", str(tmp_path), "--sid", "S-1-5-21-1-2-3-4", "--", "x"]) == (
        tmp_path, "S-1-5-21-1-2-3-4", "x")
    with pytest.raises(ValueError):
        winsandbox.parse_stage2(["--workspace", str(tmp_path), "--sid", "S-1-1-0", "--", "x"])


def _windows_tool(tmp_path, monkeypatch, configured, **kwargs):
    from quark.tools import shell as shell_module
    from quark.tools.approval import approve_all
    from quark.tools.winshell import WindowsShell

    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(shell_module, "find_sandbox", lambda: ("windows", sys.executable))
    monkeypatch.setattr(winusers, "configured", lambda: configured)
    return shell_module.RunShellTool(tmp_path, confirm=approve_all, windows_shell=WindowsShell("cmd", None), **kwargs)


def test_run_shell_cuts_the_network_on_windows_once_set_up(tmp_path, monkeypatch):
    tool = _windows_tool(tmp_path, monkeypatch, True, network=False)
    argv, _ = tool._argv("echo hi")
    assert argv[-4:-2] == ["--network", "off"]
    assert "No network access." in tool.description
    assert "refused" not in tool.description


def test_run_shell_still_refuses_a_cut_network_without_setup(tmp_path, monkeypatch):
    tool = _windows_tool(tmp_path, monkeypatch, False, network=False)
    assert tool._argv("echo hi") is None
    assert "quark sandbox setup" in tool.unavailable_error


def test_run_shell_passes_the_proxy_port_once_set_up(tmp_path, monkeypatch):
    from quark.tools.netfilter import DomainProxy

    tool = _windows_tool(tmp_path, monkeypatch, True, allow_domains=["github.com"])
    proxy = DomainProxy(["github.com"], unix=False)
    proxy.port = 4321
    argv, _ = tool._argv("echo hi", proxy)
    assert argv[-4:-2] == ["--network", "proxy:4321"]


def test_netfilter_supports_windows_only_once_set_up(monkeypatch):
    from quark.tools.netfilter import is_supported

    monkeypatch.setattr(winusers, "configured", lambda: False)
    assert not is_supported(("windows", sys.executable))
    monkeypatch.setattr(winusers, "configured", lambda: True)
    assert is_supported(("windows", sys.executable))


def test_status_off_windows(capsys):
    if os.name == "nt":
        pytest.skip("checks the message off Windows")
    lines = []
    assert winusers.status(lines.append) == 0
    assert "Windows only" in lines[0]


def test_parse_probe_reads_the_last_verdict():
    assert winusers.parse_probe("noise\r\nBLOCKED\r\n") == "blocked"
    assert winusers.parse_probe("OPEN") == "open"
    assert winusers.parse_probe("UNKNOWN 10060") == "unknown"
    assert winusers.parse_probe("") == "unknown"
    assert winusers.parse_probe("Exception: something") == "unknown"


def test_network_usable_only_refuses_a_seen_open_network():
    assert winusers.network_usable(None)
    assert winusers.network_usable({"network_check": "blocked"})
    assert winusers.network_usable({"network_check": "unknown"})
    assert winusers.network_usable({})
    assert not winusers.network_usable({"network_check": "open"})


# --- The real thing, on Windows with administrator rights ---------------------------------

real = pytest.mark.skipif(
    os.name != "nt" or os.environ.get("QUARK_TEST_WINDOWS_SETUP") != "1",
    reason="creates local accounts: Windows CI only (QUARK_TEST_WINDOWS_SETUP=1)",
)


# The launcher (a separate process) keeps its files in the real ~/.quark, so these tests do
# too, not in the per-test folder conftest.py sets.
REAL_QUARK_HOME = Path(os.path.expanduser("~")) / ".quark"


@pytest.fixture(scope="module")
def accounts():
    lines = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("quark.config.CONFIG_DIR", REAL_QUARK_HOME)
        assert winusers.setup(lines.append) == 0, lines
        yield winusers.load_store()
        assert winusers.remove(lines.append) == 0, lines
    names = subprocess.run(["net", "user"], capture_output=True, text=True).stdout
    assert winusers.OFFLINE_NAME not in names and winusers.ONLINE_NAME not in names


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.config.CONFIG_DIR", REAL_QUARK_HOME)
    path = tmp_path / "project"
    path.mkdir()
    return path


def sandboxed(workspace: Path, code: str, network: str = "on", timeout: int = 120) -> subprocess.CompletedProcess:
    argv = winsandbox.launcher_argv(workspace, [sys.executable, "-c", code], network=network)
    return subprocess.run(argv, cwd=workspace, capture_output=True, text=True, timeout=timeout)


CONNECT = (
    "import socket, sys\n"
    "try:\n"
    "    socket.create_connection(('github.com', 443), timeout=8).close(); print('OPEN')\n"
    "except OSError as exc:\n"
    "    print('BLOCKED', exc); sys.exit(3)\n"
)


@real
def test_real_setup_checked_the_network_cut(accounts):
    assert accounts.get("network_check") == "blocked", accounts.get("network_check")


@real
def test_real_network_off_is_refused_when_the_rule_does_nothing(accounts, workspace):
    path = REAL_QUARK_HOME / "sandbox" / winusers.STORE_FILE
    saved = path.read_text(encoding="utf-8")
    data = json.loads(saved)
    data["network_check"] = "open"  # as if group policy ignored the rule
    path.write_text(json.dumps(data), encoding="utf-8")
    try:
        result = sandboxed(workspace, "print('RAN')", network="off")
        assert result.returncode == winsandbox.SETUP_FAILED, result.stdout + result.stderr
        assert "RAN" not in result.stdout
        assert "ignore rules" in result.stderr
        result = sandboxed(workspace, "print('RAN')")  # network on still works
        assert result.stdout.strip() == "RAN", result.stdout + result.stderr
    finally:
        path.write_text(saved, encoding="utf-8")


@real
def test_real_runs_as_the_sandbox_account(accounts, workspace):
    result = sandboxed(workspace, "import getpass; print(getpass.getuser())")
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == winusers.ONLINE_NAME
    result = sandboxed(workspace, "import getpass; print(getpass.getuser())", network="off")
    assert result.stdout.strip() == winusers.OFFLINE_NAME, result.stderr


@real
def test_real_network_on_and_off(accounts, workspace):
    result = sandboxed(workspace, CONNECT)
    assert result.returncode == 0, result.stdout + result.stderr
    result = sandboxed(workspace, CONNECT, network="off")
    assert result.returncode == 3, result.stdout + result.stderr


@real
def test_real_domain_filter_through_the_proxy(accounts, workspace):
    from quark.tools.approval import approve_all
    from quark.tools.shell import RunShellTool
    from quark.tools.winshell import WindowsShell

    tool = RunShellTool(
        workspace, confirm=approve_all, allow_domains=["github.com"], windows_shell=WindowsShell("cmd", None)
    )
    fetch = (
        "import sys, urllib.request\n"
        "try:\n"
        "    urllib.request.urlopen(sys.argv[1], timeout=20).read(1); print('FETCHED', sys.argv[1])\n"
        "except Exception as exc:\n"
        "    print('REFUSED', sys.argv[1], exc)\n"
    )
    (workspace / "fetch.py").write_text(fetch)
    allowed = tool.run(f'"{sys.executable}" fetch.py https://github.com')
    assert "FETCHED https://github.com" in allowed, allowed
    refused = tool.run(f'"{sys.executable}" fetch.py https://example.com')
    assert "REFUSED https://example.com" in refused, refused
    (workspace / "connect.py").write_text(CONNECT)
    direct = tool.run(f'"{sys.executable}" connect.py')
    assert "BLOCKED" in direct, direct  # straight past the proxy: no network


@real
def test_real_home_folder_is_closed(accounts, workspace):
    secret = Path.home() / f"quark-secret-{uuid.uuid4().hex}.txt"
    secret.write_text("secret")
    try:
        code = (
            "import os, sys\n"
            f"p = {str(secret)!r}\n"
            "try:\n"
            "    print('READ', open(p).read()); sys.exit(0)\n"
            "except OSError as exc:\n"
            "    print('DENIED', exc); sys.exit(3)\n"
        )
        result = sandboxed(workspace, code)
        assert result.returncode == 3, result.stdout + result.stderr
        result = sandboxed(workspace, f"import os; print(os.listdir({str(Path.home())!r}))")
        assert result.returncode != 0, result.stdout
    finally:
        secret.unlink()


@real
def test_real_workspace_works_and_outside_does_not(accounts, workspace, tmp_path):
    code = (
        "import os, tempfile, shutil\n"
        "open('a.txt', 'w').write('x'); os.rename('a.txt', 'b.txt')\n"
        "d = tempfile.mkdtemp(); open(os.path.join(d, 'f'), 'w').write('x'); shutil.rmtree(d)\n"
        "os.mkdir('private', 0o700); open(os.path.join('private', 'f'), 'w').write('x')\n"
        "print('ok')\n"
    )
    result = sandboxed(workspace, code)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (workspace / "b.txt").exists() and (workspace / "private" / "f").exists()
    outside = tmp_path / "outside.txt"
    result = sandboxed(workspace, f"open({str(outside)!r}, 'w').write('x')")
    assert result.returncode != 0 and not outside.exists()


@real
def test_real_git_works_and_hooks_stay_closed(accounts, workspace):
    import shutil

    git = shutil.which("git")
    if not git:
        pytest.skip("git not installed")
    subprocess.run([git, "init", "-q"], cwd=workspace, check=True)
    (workspace / "a.txt").write_text("a")
    subprocess.run([git, "add", "a.txt"], cwd=workspace, check=True)
    argv = winsandbox.launcher_argv(workspace, [
        git, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
        "-c", f"safe.directory={str(workspace).replace(os.sep, '/')}", "commit", "-q", "-m", "x",
    ])
    result = subprocess.run(argv, cwd=workspace, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    result = sandboxed(workspace, f"open({str(workspace / '.git' / 'hooks' / 'pre-commit')!r}, 'w').write('x')")
    assert result.returncode != 0
    result = sandboxed(workspace, f"import os; os.rename({str(workspace / '.git')!r}, {str(workspace / 'g')!r})")
    assert result.returncode != 0 and (workspace / ".git").is_dir()


@real
def test_real_git_bash_runs(accounts, workspace):
    from quark.tools.winshell import find_git_bash

    bash = find_git_bash()
    if not bash:
        pytest.skip("Git Bash not installed")
    argv = winsandbox.launcher_argv(workspace, [bash, "-c", "echo hi > b.txt && cat b.txt"], network="off")
    result = subprocess.run(argv, cwd=workspace, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0 and "hi" in result.stdout, result.stdout + result.stderr


@real
def test_real_timeout_stops_the_command(accounts, workspace):
    import time

    from quark.tools.approval import approve_all
    from quark.tools.shell import RunShellTool
    from quark.tools.winshell import WindowsShell

    tool = RunShellTool(workspace, confirm=approve_all, network=False, windows_shell=WindowsShell("cmd", None))
    marker = workspace / "late.txt"
    output = tool.run(
        f'"{sys.executable}" -c "import time; time.sleep(8); open(r\'{marker}\', \'w\').write(\'x\')"', timeout=3
    )
    assert "timed out" in output, output
    time.sleep(8)
    assert not marker.exists()  # the job reached the command across the account change


def test_cargo_credentials_are_kept_from_the_sandbox_accounts(tmp_path):
    """~/.cargo is opened to the accounts so cargo finds its toolchain; the crates.io token in
    it must stay closed (a deny entry is put on it, at setup and before each command)."""
    from quark.tools import winusers

    home = tmp_path / "home"
    cargo = home / ".cargo"
    (cargo / "bin").mkdir(parents=True)
    (cargo / "credentials.toml").write_text('[registry]\ntoken = "cio_secret"\n')
    (cargo / "config.toml").write_text("")
    environ = {"PATH": str(cargo / "bin"), "USERPROFILE": str(home)}
    opened = winusers.read_paths(environ, home=str(home))
    assert str(cargo) in opened  # opened for the toolchain…
    assert winusers.secret_files(opened) == [str(cargo / "credentials.toml")]  # …but not this
