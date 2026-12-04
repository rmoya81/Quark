from quark.tools.sandbox import build_sandboxed_argv, bwrap_path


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
