import shutil
import socket
import sys
import threading
import uuid
from pathlib import Path

import pytest

from quark.tools import sandbox as sandbox_module
from quark.tools.sandbox import (
    build_sandboxed_argv,
    build_seatbelt_argv,
    bwrap_path,
    find_sandbox,
    sandbox_argv,
    seatbelt_profile,
)
from quark.tools.shell import RunShellTool


def test_bwrap_path_uses_shutil_which(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/bwrap" if name == "bwrap" else None)
    assert bwrap_path() == "/usr/bin/bwrap"


def test_bwrap_path_none_when_not_installed(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert bwrap_path() is None


def test_build_sandboxed_argv_shape(tmp_path):
    argv = build_sandboxed_argv("/usr/bin/bwrap", "echo hello", tmp_path)

    assert argv[0] == "/usr/bin/bwrap"
    assert argv[-3:] == ["sh", "-c", "echo hello"]
    assert argv.count("--ro-bind") == 1
    ro_index = argv.index("--ro-bind")
    assert argv[ro_index + 1 : ro_index + 3] == ["/", "/"]


def test_build_sandboxed_argv_binds_workspace_writable(tmp_path):
    workspace = tmp_path / "project"
    workspace.mkdir()

    argv = build_sandboxed_argv("/usr/bin/bwrap", "ls", workspace)

    bind_index = argv.index("--bind")
    assert argv[bind_index + 1 : bind_index + 3] == [str(workspace), str(workspace)]
    assert "--unshare-pid" in argv
    assert "--die-with-parent" in argv


def test_build_sandboxed_argv_workspace_under_tmp_overlays_tmpfs(tmp_path):
    # On Linux, pytest's tmp_path lives under /tmp; the workspace bind must come
    # after the tmpfs mount of /tmp so it overlays (and isn't masked by) it. This
    # is argv string-building only, so it's exercised on every host OS even
    # though bwrap itself only runs on Linux; skip the /tmp-location sanity
    # check there, since macOS resolves tmp_path through /private and Windows
    # has no /tmp at all.
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    argv = build_sandboxed_argv("/usr/bin/bwrap", "pwd", workspace)

    tmpfs_index = argv.index("--tmpfs")
    bind_index = argv.index("--bind")
    assert tmpfs_index < bind_index


def test_build_sandboxed_argv_shares_network_by_default(tmp_path):
    assert "--unshare-net" not in build_sandboxed_argv("/usr/bin/bwrap", "ls", tmp_path)


def test_build_sandboxed_argv_network_off_unshares_net(tmp_path):
    argv = build_sandboxed_argv("/usr/bin/bwrap", "ls", tmp_path, network=False)

    assert "--unshare-net" in argv
    assert argv[-3:] == ["sh", "-c", "ls"]


def test_seatbelt_profile_denies_writes_but_allows_workspace():
    profile = seatbelt_profile()

    assert "(allow default)" in profile
    assert "(deny file-write*)" in profile
    assert '(subpath (param "WORKSPACE"))' in profile
    assert "network" not in profile


def test_seatbelt_profile_network_off():
    assert "(deny network*)" in seatbelt_profile(network=False)


def test_build_seatbelt_argv_shape(tmp_path):
    argv = build_seatbelt_argv("/usr/bin/sandbox-exec", "echo hi", tmp_path, network=False)

    assert argv[0] == "/usr/bin/sandbox-exec"
    profile = argv[argv.index("-p") + 1]
    assert profile.startswith(seatbelt_profile(network=False).rsplit("(deny network*)", 1)[0])
    assert profile.rstrip().endswith("(deny network*)")
    assert f"WORKSPACE={Path(tmp_path).resolve()}" in argv
    assert any(arg.startswith("TMPDIR=") for arg in argv)
    assert argv[-3:] == ["sh", "-c", "echo hi"]


def test_sandbox_argv_dispatches_by_kind(tmp_path):
    assert sandbox_argv(("bwrap", "/usr/bin/bwrap"), "ls", tmp_path)[0] == "/usr/bin/bwrap"
    assert sandbox_argv(("seatbelt", "/usr/bin/sandbox-exec"), "ls", tmp_path)[1] == "-p"


def test_find_sandbox_linux(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sandbox_module, "bwrap_path", lambda: "/usr/bin/bwrap")
    assert find_sandbox() == ("bwrap", "/usr/bin/bwrap")

    monkeypatch.setattr(sandbox_module, "bwrap_path", lambda: None)
    assert find_sandbox() is None


def test_find_sandbox_macos(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sandbox_module.os.path, "exists", lambda path: path == "/usr/bin/sandbox-exec")
    assert find_sandbox() == ("seatbelt", "/usr/bin/sandbox-exec")


def test_find_sandbox_windows(monkeypatch):
    # The write-restricted token (winsandbox.py), run by this same Python.
    monkeypatch.setattr(sys, "platform", "win32")
    assert find_sandbox() == ("windows", sys.executable)


def test_sandbox_argv_refuses_the_windows_kind(tmp_path):
    with pytest.raises(ValueError):
        sandbox_argv(("windows", sys.executable), "echo", tmp_path)


# The tests below run commands under the real sandbox of this machine (bwrap on
# Linux, sandbox-exec on macOS) and are skipped where there isn't one. Windows has its
# own in test_winsandbox.py.
real_sandbox = pytest.mark.skipif(
    find_sandbox() is None or sys.platform == "win32", reason="no bwrap/sandbox-exec on this machine"
)


def _run_python(tool: RunShellTool, workspace: Path, code: str) -> str:
    script = workspace / "check.py"
    script.write_text(code)
    return tool.run(command=f'"{sys.executable}" check.py')


@real_sandbox
def test_real_sandbox_confines_writes(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    # Outside both the workspace and the temp dirs the sandbox leaves writable.
    outside = Path.home() / f".quark-sandbox-test-{uuid.uuid4().hex}"
    tool = RunShellTool(workspace, confirm=lambda command: True, sandbox=True)
    try:
        output = _run_python(
            tool,
            workspace,
            "from pathlib import Path\n"
            "Path('inside.txt').write_text('ok')\n"
            "try:\n"
            f"    Path({str(outside)!r}).write_text('escaped')\n"
            "    print('OUTSIDE-WRITTEN')\n"
            "except OSError as error:\n"
            "    print('OUTSIDE-DENIED', error)\n",
        )
        assert "OUTSIDE-DENIED" in output, output
        assert not outside.exists()
        assert (workspace / "inside.txt").read_text() == "ok"
    finally:
        if outside.exists():
            outside.unlink()


def _local_server():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(4)

    def accept():
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            connection.close()

    threading.Thread(target=accept, daemon=True).start()
    return server


_CONNECT = (
    "import socket, sys\n"
    "try:\n"
    "    socket.create_connection(('127.0.0.1', int(sys.argv[1]) if len(sys.argv) > 1 else {port}), timeout=5).close()\n"
    "    print('CONNECTED')\n"
    "except OSError as error:\n"
    "    print('NO-NETWORK', error)\n"
)


@real_sandbox
@pytest.mark.parametrize("network", [True, False])
def test_real_sandbox_network(tmp_path, network):
    server = _local_server()
    try:
        port = server.getsockname()[1]
        tool = RunShellTool(tmp_path, confirm=lambda command: True, sandbox=True, network=network)
        output = _run_python(tool, tmp_path, _CONNECT.format(port=port))
    finally:
        server.close()

    if network:
        assert "CONNECTED" in output, output
    else:
        assert "NO-NETWORK" in output, output


def test_sandbox_keeps_git_hooks_and_config_read_only(tmp_path):
    workspace = tmp_path / "project"
    (workspace / ".git" / "hooks").mkdir(parents=True)
    (workspace / ".git" / "config").write_text("[core]\n")
    argv = build_sandboxed_argv("/usr/bin/bwrap", "ls", workspace)
    hooks = str(workspace / ".git" / "hooks")
    assert argv[argv.index(hooks) - 1] == "--ro-bind"
    assert argv.index(hooks) > argv.index("--bind")  # on top of the writable workspace
    profile = seatbelt_profile(read_only=[workspace / ".git" / "hooks"])
    assert "(deny file-write* (subpath" in profile and "hooks" in profile


def test_sandbox_hides_credentials_but_never_the_workspace(tmp_path, monkeypatch):
    from quark.tools import sandbox

    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".quark" / "work").mkdir(parents=True)
    (home / ".netrc").write_text("machine x password y\n")
    monkeypatch.setattr(sandbox.Path, "home", classmethod(lambda cls: home))
    argv = build_sandboxed_argv("/usr/bin/bwrap", "ls", tmp_path / "elsewhere")
    assert str(home / ".ssh") in argv and str(home / ".quark") in argv
    assert argv[argv.index(str(home / ".netrc")) - 1] == "/dev/null"
    inside = build_sandboxed_argv("/usr/bin/bwrap", "ls", home / ".quark" / "work")
    assert str(home / ".quark") not in inside  # hiding it would hide the workspace too


def test_momentum_runs_a_sandboxed_command_without_asking(tmp_path, monkeypatch):
    from quark.tools import shell as shell_module
    from quark.tools.shell import RunShellTool

    asked = []
    tool = RunShellTool(tmp_path, confirm=lambda detail: asked.append(detail) or False)
    monkeypatch.setattr(shell_module, "find_sandbox", lambda: None)
    tool.auto_isolated = True
    tool.refused_log = []
    # No sandbox here: refused without asking, and the model told why.
    refused = tool.run("echo hi")
    assert refused.startswith("Error: command not run") and "no sandbox" in refused
    assert asked == [] and tool.refused_log == ["echo hi"]
    tool.auto_isolated = False  # Build: asked as always
    assert tool.run("echo again").startswith("Error: command rejected")
    assert asked == ["echo again"]
    asked.append("padding")
    seen = {}

    def fake_run(command, timeout, proxy, grants=None):
        seen["sandboxed"] = tool._sandbox_now()
        return "ran"

    monkeypatch.setattr(shell_module, "find_sandbox", lambda: ("bwrap", "/usr/bin/bwrap"))
    monkeypatch.setattr(tool, "_run", fake_run)
    tool.auto_isolated = True
    assert tool.run("echo isolated") == "ran"
    assert seen["sandboxed"] is True and len(asked) == 2
    assert tool._sandbox_now() is False  # only for that command
    # Writing outside the workspace: refused without asking.
    assert tool.run("echo x", write_paths=[str(tmp_path.parent / "out")]).startswith("Error: command not run")
    assert len(asked) == 2 and tool.refused_log == ["echo hi", "echo x"]


@pytest.mark.skipif(not shutil.which("bwrap") or sys.platform != "linux", reason="needs bubblewrap")
def test_an_isolated_momentum_command_really_cant_write_outside(tmp_path):
    from quark.tools.sandbox import find_sandbox
    from quark.tools.shell import RunShellTool

    if find_sandbox() is None:
        pytest.skip("bubblewrap can't run here")
    outside = tmp_path / "outside.txt"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    tool = RunShellTool(workspace, confirm=lambda detail: False)
    tool.auto_isolated = True
    result = tool.run(f"echo in > inside.txt; echo out > {outside}; echo done")
    assert (workspace / "inside.txt").read_text() == "in\n"
    assert not outside.exists(), result
