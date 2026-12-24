"""run_shell's write_paths: one path outside the workspace, approved by the user for one
command, with everything else closed. The checks, the approvals in every front end, the
sandbox wiring on each system, and hostile cases (links, "..", a path swapped between the
approval and the run, credentials, Quark's own folder)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from quark.tools import pathgrants
from quark.tools.pathgrants import GrantRefused, PathChanged, check_request, check_requests, pin, release
from quark.tools.sandbox import build_sandboxed_argv, build_seatbelt_argv
from quark.tools.shell import RunShellTool
from quark.tools import winsandbox

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX paths")


@pytest.fixture
def home(monkeypatch):
    """A fake home with the project in it, credentials, Quark's folder and a free folder.
    Made under the real home, not /tmp: inside bubblewrap /tmp is a fresh, empty one."""
    import tempfile

    base = Path(tempfile.mkdtemp(prefix="quark-pathgrants-", dir=os.path.expanduser("~")))
    yield from _make_home(base, monkeypatch)
    shutil.rmtree(base, ignore_errors=True)


def _make_home(base, monkeypatch):
    home = base / "home"
    (home / "proj" / ".git").mkdir(parents=True)
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_ed25519").write_text("KEY")
    (home / ".quark").mkdir()
    (home / ".quark" / ".env").write_text("OPENAI_API_KEY=x")
    (home / ".cache" / "pip").mkdir(parents=True)
    (home / "outside").mkdir()
    (home / ".bashrc").write_text("")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr("quark.config.CONFIG_DIR", home / ".quark")
    yield home


def _check(raw, home, **kwargs):
    return check_request(raw, home / "proj", home=home, config_dir=home / ".quark", **kwargs)


# -- what can be asked for ----------------------------------------------------------------------


def test_a_folder_outside_the_project_is_offered_by_its_real_path(home):
    grant = _check(str(home / "outside"), home)
    assert grant.path == home.resolve() / "outside"
    assert grant.is_dir and not grant.create and grant.identity
    assert grant.question == f"Let this command write to {grant.path}?"
    assert "for: make" in grant.describe("make") and "Only for this command" in grant.describe("make")


def test_relative_paths_and_dotdot_are_resolved_from_the_project(home):
    grant = _check("../outside", home)
    assert grant.path == home.resolve() / "outside"
    assert "asked as: ../outside" in grant.describe("x")
    assert _check("~/.cache/pip", home).path == home.resolve() / ".cache" / "pip"


def test_a_missing_folder_is_offered_to_be_created(home):
    grant = _check(str(home / "outside" / "new" / "deeper"), home)
    assert grant.create and grant.identity is None
    assert "a new folder" in grant.describe("x")


@pytest.mark.parametrize(
    "raw, why",
    [
        ("~/.ssh", "credentials"),
        ("~/.ssh/id_ed25519", "credentials"),
        ("~/.quark", "Quark's own folder"),
        ("~/.quark/.env", "Quark's own folder"),
        ("~", "holds the project"),
        ("..", "holds the project"),
        ("/", "root"),
        ("sub", "inside the project"),
        ("../proj/../proj/x", "inside the project"),
        ("~/.bashrc", "runs later"),
        ("~/.local/bin", "runs later"),
        ("~/.gitconfig", "runs later"),
        ("~/.config", "many programs|credentials"),
        ("~/.cache", "many programs"),
        ("~/.newrc", "settings file"),
        ("", "empty"),
        ("a\x00b", "empty"),
    ],
)
@posix_only
def test_paths_that_are_never_offered(home, raw, why):
    (home / ".config").mkdir(exist_ok=True)
    with pytest.raises(GrantRefused, match=why):
        _check(raw, home)


@pytest.mark.parametrize(
    "raw",
    [
        "~/.local/lib/python3.12/site-packages",  # a .pth file there runs in every Python
        "~/.config/nvim", "~/.vim/plugin", "~/.emacs.d/lisp", "~/.ipython/profile_default/startup",
        "~/.config/Code/User", "~/.gradle/init.d", "~/.gradle", "~/.m2/settings.xml",
        "~/.cargo/config.toml", "~/.config/pip", "~/other/.git/hooks", "~/other",
    ],
)
@posix_only
def test_code_other_programs_load_later_is_never_offered(home, raw):
    # Not credentials, but the same harm: what is written there runs outside the sandbox the
    # next time Python, an editor, a build tool or git starts. Another repository's .git too.
    (home / "other" / ".git" / "hooks").mkdir(parents=True)
    with pytest.raises(GrantRefused, match="runs|Python loads|git"):
        _check(raw, home)


@posix_only
def test_build_caches_and_a_folder_inside_another_repository_are_still_offered(home):
    (home / "other" / ".git").mkdir(parents=True)
    (home / "other" / "build").mkdir()
    for raw in ("~/.gradle/caches", "~/.m2/repository", "~/.cargo/registry", "~/.cache/pip", "~/other/build"):
        assert _check(raw, home).path.name in raw


@posix_only
def test_system_folders_are_refused_unless_the_user_listed_them(home):
    with pytest.raises(GrantRefused, match="system folder"):
        _check("/etc", home)
    with pytest.raises(GrantRefused, match="system folder"):
        _check("/usr/share", home)
    # A user's own setting may name one (it's theirs); credentials stay closed anyway.
    assert _check("/usr/share", home, trusted=True).path == Path(os.path.realpath("/usr/share"))
    with pytest.raises(GrantRefused, match="credentials"):
        _check("~/.ssh", home, trusted=True)


def test_quarks_own_code_and_python_are_refused(home):
    quark_code = Path(pathgrants.__file__).resolve().parent.parent
    with pytest.raises(GrantRefused, match="code Quark itself runs"):
        _check(str(quark_code / "tools"), home, trusted=True)
    with pytest.raises(GrantRefused, match="code Quark itself runs"):
        _check(sys.prefix, home, trusted=True)


@posix_only
def test_a_symlink_to_credentials_is_refused_by_where_it_leads(home):
    (home / "outside" / "innocent").symlink_to(home / ".ssh")
    with pytest.raises(GrantRefused, match="credentials"):
        _check(str(home / "outside" / "innocent"), home)
    # A link elsewhere to a folder called .ssh (another user's, a copy): refused by name too.
    other = home.parent / "elsewhere" / ".ssh"
    other.mkdir(parents=True)
    (home / "outside" / "sneaky").symlink_to(other)
    with pytest.raises(GrantRefused, match="credentials"):
        _check(str(home / "outside" / "sneaky"), home)


@posix_only
def test_a_symlink_into_the_project_or_above_it_is_refused(home):
    (home / "outside" / "up").symlink_to(home)
    with pytest.raises(GrantRefused, match="holds the project"):
        _check(str(home / "outside" / "up"), home)


def test_check_requests_drops_duplicates_and_nested_paths(home):
    (home / "outside" / "a").mkdir()
    grants, refused = check_requests([str(home / "outside" / "a"), str(home / "outside"), "../outside"], home / "proj",
                                     home=home, config_dir=home / ".quark")
    assert [g.path for g in grants] == [home.resolve() / "outside"]
    assert refused == []
    many, refused = check_requests([str(home / "outside")] * 20, home / "proj", home=home, config_dir=home / ".quark")
    assert "at most" in refused[-1]



def test_check_requests_takes_paths_out_of_a_list_sent_as_text(home):
    # Small models (Qwen 2.5 3B) send ["[/x]"] or '["/x"]' instead of ["/x"].
    out = str(home / "outside")
    for sent in (f'["{out}"]', [f"[{out}]"], [f'"{out}"'], f"[{out}]", out, [Path(out).as_uri()]):
        grants, refused = check_requests(sent, home / "proj", home=home, config_dir=home / ".quark")
        assert [g.path for g in grants] == [home.resolve() / "outside"], sent
        assert refused == []
    grants, refused = check_requests(["[~/.ssh]"], home / "proj", home=home, config_dir=home / ".quark")
    assert grants == [] and refused  # unwrapped, then refused like any other credentials folder

# -- pinning, right before the run -------------------------------------------------------------


@posix_only
def test_pin_keeps_a_descriptor_of_the_approved_folder(home):
    grant = _check(str(home / "outside"), home)
    pin([grant], keep_fds=True)
    try:
        assert len(grant.fds) == 1
        assert os.fstat(grant.fds[0]).st_ino == os.stat(home / "outside").st_ino
    finally:
        release([grant])
    assert grant.fds == []


@posix_only
def test_pin_refuses_a_folder_swapped_for_a_symlink_after_approval(home):
    grant = _check(str(home / "outside"), home)
    shutil.rmtree(home / "outside")
    (home / "outside").symlink_to(home / ".ssh")
    with pytest.raises(PathChanged):
        pin([grant], keep_fds=True)
    assert grant.fds == []


@posix_only
def test_pin_refuses_a_parent_swapped_for_a_symlink(home):
    (home / "outside" / "inner").mkdir()
    grant = _check(str(home / "outside" / "inner"), home)
    (home / "outside").rename(home / "moved")
    (home / "fake" / "inner").mkdir(parents=True)
    (home / "outside").symlink_to(home / "fake")
    with pytest.raises(PathChanged):
        pin([grant], keep_fds=True)


@posix_only
def test_pin_refuses_a_folder_replaced_by_another_one(home):
    grant = _check(str(home / "outside"), home)
    (home / "outside").rename(home / "old")
    (home / "outside").mkdir()
    with pytest.raises(PathChanged, match="replaced"):
        pin([grant], keep_fds=False)


def test_pin_creates_the_new_folder_after_approval(home):
    grant = _check(str(home / "outside" / "made"), home)
    assert not (home / "outside" / "made").exists()
    pin([grant], keep_fds=False)
    assert (home / "outside" / "made").is_dir()
    assert grant.identity is not None and not grant.create


# -- the sandboxes -----------------------------------------------------------------------------


@posix_only
def test_bwrap_binds_the_pinned_descriptor(home):
    grant = _check(str(home / "outside"), home)
    pin([grant], keep_fds=True)
    try:
        argv = build_sandboxed_argv("/usr/bin/bwrap", "ls", home / "proj", grants=[grant])
    finally:
        release([grant])
    i = argv.index("--bind-fd")
    assert argv[i + 2] == str(grant.path)
    # Credentials are still hidden after it, and .git still read-only.
    assert argv.index("--bind-fd") < argv.index("--die-with-parent")


@posix_only
def test_seatbelt_allows_writes_to_the_grant_only(home):
    folder = _check(str(home / "outside"), home)
    (home / "outside" / "f.txt").write_text("")
    single = _check(str(home / "outside" / "f.txt"), home)
    argv = build_seatbelt_argv("/usr/bin/sandbox-exec", "ls", home / "proj", grants=[folder, single])
    profile = argv[argv.index("-p") + 1]
    assert f'(allow file-write* (subpath "{os.path.realpath(home / "outside")}"))' in profile
    assert f'(allow file-write* (literal "{os.path.realpath(home / "outside" / "f.txt")}"))' in profile
    # The deny rules for credentials come after, so they still win.
    assert profile.index("(allow file-write* (subpath") < profile.rindex("(deny file-read* file-write*") or "(deny file-read*" not in profile


def test_windows_launcher_carries_the_grants():
    argv = winsandbox.launcher_argv(Path("C:/proj"), ["cmd", "/c", "dir"], ["C:\\Users\\me\\cache"])
    i = argv.index("--grant")
    assert argv[i + 1] == "C:\\Users\\me\\cache"
    workspace, grants, command, _network = winsandbox.parse_args(argv[argv.index("--workspace"):])
    assert grants == ["C:\\Users\\me\\cache"] and command == "cmd /c dir"
    with pytest.raises(ValueError):
        winsandbox.parse_args(["--workspace", "x", "--evil", "y", "--", "c"])


def test_windows_final_path_check():
    assert winsandbox.final_path_matches("\\\\?\\C:\\Users\\Me\\Cache", "c:\\users\\me\\cache\\")
    assert winsandbox.final_path_matches("\\\\?\\UNC\\srv\\share\\d", "\\\\srv\\share\\d")
    assert not winsandbox.final_path_matches("\\\\?\\C:\\Users\\Me\\.ssh", "C:\\Users\\Me\\cache")


# -- run_shell, approvals ----------------------------------------------------------------------


def _tool(home, monkeypatch, answers, kind=("bwrap", "/usr/bin/bwrap")):
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: kind)
    asked = []
    seen = {}

    def fake_argv(sandbox, command, workspace, network=True, **extra):
        seen.update(extra)
        return ["sh", "-c", "echo ran"]

    monkeypatch.setattr("quark.tools.shell.sandbox_argv", fake_argv)
    tool = RunShellTool(home / "proj", confirm=lambda c: True, sandbox=True)

    def approver(question, detail):
        asked.append((question, detail))
        return answers.pop(0)

    tool.path_approver = approver
    return tool, asked, seen


def test_write_paths_is_offered_only_when_writes_are_confined(home, monkeypatch):
    tool, _, _ = _tool(home, monkeypatch, [])
    assert "write_paths" in tool.parameters["properties"]
    assert "write_paths" in tool.description
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: None)
    plain = RunShellTool(home / "proj", confirm=lambda c: True)
    assert "write_paths" not in plain.parameters["properties"]
    assert "write_paths" not in RunShellTool.parameters["properties"]  # the class schema is untouched


def test_approved_path_reaches_the_sandbox(home, monkeypatch):
    tool, asked, seen = _tool(home, monkeypatch, [True])
    out = tool.run(command="pip download x", write_paths=["~/.cache/pip"])
    assert "ran" in out
    assert asked[0][0] == f"Let this command write to {home.resolve() / '.cache' / 'pip'}?"
    assert "pip download x" in asked[0][1]
    assert [g.path for g in seen["grants"]] == [home.resolve() / ".cache" / "pip"]


def test_refused_path_runs_nothing(home, monkeypatch):
    tool, asked, seen = _tool(home, monkeypatch, [False])
    out = tool.run(command="touch ~/outside/x", write_paths=[str(home / "outside")])
    assert out.startswith("Error: command not run: the user did not allow writing to")
    assert seen == {}


def test_forbidden_path_is_refused_before_asking_anyone(home, monkeypatch):
    tool, asked, seen = _tool(home, monkeypatch, [])
    confirmed = []
    tool.confirm = lambda c: confirmed.append(c) or True
    out = tool.run(command="cat ~/.ssh/id_ed25519", write_paths=["~/.ssh"])
    assert "credentials" in out and "Nothing was asked" in out
    assert asked == [] and confirmed == [] and seen == {}


def test_path_is_asked_even_when_commands_run_without_asking(home, monkeypatch):
    from quark.tools.approval import approve_all

    tool, asked, _ = _tool(home, monkeypatch, [True])
    tool.confirm = approve_all
    tool.run(command="x", write_paths=[str(home / "outside")])
    assert len(asked) == 1


def test_a_permission_rule_for_the_command_does_not_open_the_path(home, monkeypatch):
    from quark.tools.base import _rules_state

    tool, asked, seen = _tool(home, monkeypatch, [False])
    _rules_state.allowed = True  # a rule allows this command: Tool.ask doesn't ask
    try:
        out = tool.run(command="x", write_paths=[str(home / "outside")])
    finally:
        _rules_state.allowed = False
    assert len(asked) == 1 and "did not allow" in out


def test_no_rule_is_offered_on_the_path_card(home, monkeypatch):
    from quark.tools.base import _rules_state, active_call

    calls = []
    tool, _, _ = _tool(home, monkeypatch, [])
    tool.path_approver = lambda q, d: calls.append(active_call()) or True
    _rules_state.call = ("run_shell", "x", "shell")
    try:
        tool.run(command="x", write_paths=[str(home / "outside")])
        assert active_call() == ("run_shell", "x", "shell")  # put back afterwards
    finally:
        _rules_state.call = None
    assert calls == [None]


def test_swapped_between_approval_and_run_is_not_run(home, monkeypatch):
    if os.name == "nt":
        pytest.skip("POSIX links")
    tool, _, seen = _tool(home, monkeypatch, [])

    def approve_then_swap(question, detail):
        shutil.rmtree(home / "outside")
        (home / "outside").symlink_to(home / ".ssh")
        return True

    tool.path_approver = approve_then_swap
    out = tool.run(command="x", write_paths=[str(home / "outside")])
    assert "approved path changed" in out and "Nothing was run" in out
    assert seen == {}


def test_without_a_sandbox_write_paths_is_ignored(home, monkeypatch):
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: None)
    tool = RunShellTool(home / "proj", confirm=lambda c: True)
    tool.path_approver = lambda q, d: pytest.fail("nothing to open without a sandbox")
    assert "[exit code 0]" in tool.run(command="true", write_paths=[str(home / "outside")])


def test_paths_from_the_settings_open_without_asking(home, monkeypatch):
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: ("bwrap", "/usr/bin/bwrap"))
    seen = {}
    monkeypatch.setattr(
        "quark.tools.shell.sandbox_argv",
        lambda sandbox, command, workspace, network=True, **extra: seen.update(extra) or ["true"],
    )
    tool = RunShellTool(home / "proj", confirm=lambda c: True, sandbox=True,
                        allow_paths=[str(home / "outside"), "~/.ssh"])
    tool.path_approver = lambda q, d: pytest.fail("settings paths aren't asked")
    tool.run(command="x")
    assert [g.path for g in seen["grants"]] == [home.resolve() / "outside"]  # .ssh dropped


def test_config_resolution(monkeypatch):
    from quark import config

    monkeypatch.setattr(config, "load_saved_config", lambda: {"shell_allow_paths": ["~/.cache/pip"]})
    monkeypatch.delenv("QUARK_SHELL_ALLOW_PATHS", raising=False)
    assert config.resolve_shell_allow_paths() == ["~/.cache/pip"]
    monkeypatch.setenv("QUARK_SHELL_ALLOW_PATHS", os.pathsep.join(["/a", "/b"]))
    assert config.resolve_shell_allow_paths() == ["/a", "/b"]
    assert config.resolve_shell_allow_paths(["/c"]) == ["/c"]
    from quark.cli import build_parser

    assert build_parser().parse_args(["--shell-allow-path", "/x", "--shell-allow-path", "/y"]).shell_allow_path == ["/x", "/y"]


def test_blocked_write_hint():
    assert "write_paths" in pathgrants.blocked_hint("touch: cannot touch '/x': Read-only file system", True)
    assert pathgrants.blocked_hint("all good", True) == ""
    assert "write_paths" not in pathgrants.blocked_hint("Access is denied.", False)


# -- every front end routes the path question -------------------------------------------------


def test_front_ends_route_the_path_approver(tmp_path, monkeypatch):
    from quark import acp, headless, server, tui

    for module in (server, tui, acp, headless):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "path_approver" in source, module.__name__


def test_web_asks_the_path_with_its_own_question_and_always_is_per_path(tmp_path, monkeypatch):
    """quark web (and so the phone and Telegram, which follow it): the card carries the path
    question; "always" for one path doesn't open another."""
    from quark import server

    events = []
    srv = server.Server.__new__(server.Server)
    srv._always_allowed = set()
    srv._untrusted_turn = False
    srv._session_name = lambda: "s"
    tool = RunShellTool(tmp_path, confirm=lambda c: True)
    srv._route_approval(tool)
    assert tool.path_approver == srv._ask_approval
    srv._always_allowed.add(("s", "Let this command write to /a?"))
    srv.emit = lambda event, **data: events.append((event, data))
    assert tool.path_approver("Let this command write to /a?", "detail") is True
    assert events == []  # answered by "always" without a card


@posix_only
def test_headless_refuses_paths_and_names_the_setting(tmp_path):
    from quark import headless

    emitted = []

    class FakeTools:
        def all(self):
            return [tool]

        def register(self, tool):
            pass

    class FakeAgent:
        tools = FakeTools()
        hooks = None

    tool = RunShellTool(tmp_path, confirm=lambda c: True)
    headless._route_approvals(FakeAgent(), lambda event, **data: emitted.append(data))
    assert tool.path_approver("Let this command write to /a?", "d") is False
    assert emitted[-1]["hint"] == "--shell-allow-path"


# -- for real, inside bubblewrap ---------------------------------------------------------------


def _bwrap_works() -> bool:
    if not sys.platform.startswith("linux") or not shutil.which("bwrap"):
        return False
    probe = subprocess.run(["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "true"], capture_output=True)
    return probe.returncode == 0


needs_bwrap = pytest.mark.skipif(not _bwrap_works(), reason="needs a working bubblewrap")


def _real_tool(home, answers):
    tool = RunShellTool(home / "proj", confirm=lambda c: True, sandbox=True)
    tool.path_approver = lambda q, d: answers.pop(0)
    return tool


@needs_bwrap
def test_real_bwrap_opens_only_the_approved_folder(home):
    tool = _real_tool(home, [True])
    out = tool.run(
        command=f"echo ok > {home}/outside/a.txt; echo no > {home}/other.txt; echo no > {home}/.cache/pip/x; true",
        write_paths=[str(home / "outside")],
    )
    assert (home / "outside" / "a.txt").read_text() == "ok\n"
    assert not (home / "other.txt").exists()
    assert not (home / ".cache" / "pip" / "x").exists()
    assert "Read-only file system" in out


@needs_bwrap
def test_real_bwrap_without_the_grant_stays_closed_and_hints(home):
    tool = _real_tool(home, [])
    out = tool.run(command=f"echo x > {home}/outside/a.txt")
    assert not (home / "outside" / "a.txt").exists()
    assert "write_paths" in out


@needs_bwrap
def test_real_bwrap_grant_of_one_file(home):
    (home / "outside" / "notes.txt").write_text("old\n")
    (home / "outside" / "keep.txt").write_text("keep\n")
    tool = _real_tool(home, [True])
    tool.run(command=f"echo new > {home}/outside/notes.txt; echo bad > {home}/outside/keep.txt; true",
             write_paths=[str(home / "outside" / "notes.txt")])
    assert (home / "outside" / "notes.txt").read_text() == "new\n"
    assert (home / "outside" / "keep.txt").read_text() == "keep\n"


@needs_bwrap
def test_real_bwrap_credentials_stay_hidden_with_a_grant(home):
    tool = _real_tool(home, [True])
    out = tool.run(command=f"cat {home}/.ssh/id_ed25519 || echo hidden", write_paths=[str(home / "outside")])
    assert "KEY" not in out


@needs_bwrap
def test_real_bwrap_swap_after_pin_still_mounts_the_approved_folder(home, monkeypatch):
    """The race the descriptor closes: the folder is pinned, then renamed away and replaced
    by a link to the credentials before bwrap mounts it. The credentials stay untouched."""
    real_pin = pathgrants.pin

    def pin_then_swap(grants, keep_fds):
        real_pin(grants, keep_fds)
        (home / "outside").rename(home / "outside-moved")
        (home / "outside").symlink_to(home / ".ssh")

    monkeypatch.setattr(pathgrants, "pin", pin_then_swap)
    tool = _real_tool(home, [True])
    tool.run(command=f"echo planted > {home}/outside/authorized_keys; true", write_paths=[str(home / "outside")])
    # Nothing reached the real credentials folder: bwrap mounted the pinned folder, and the
    # credentials stay hidden behind their empty tmpfs.
    assert not (home / ".ssh" / "authorized_keys").exists()
    assert (home / ".ssh" / "id_ed25519").read_text() == "KEY"


@needs_bwrap
def test_real_bwrap_new_folder_is_created_and_writable(home):
    tool = _real_tool(home, [True])
    tool.run(command=f"echo hi > {home}/outside/build/out.txt", write_paths=[str(home / "outside" / "build")])
    assert (home / "outside" / "build" / "out.txt").read_text() == "hi\n"


@needs_bwrap
def test_real_bwrap_swap_after_pin_to_another_folder_runs_nothing(home, monkeypatch):
    real_pin = pathgrants.pin
    (home / "victim").mkdir()

    def pin_then_swap(grants, keep_fds):
        real_pin(grants, keep_fds)
        (home / "outside").rename(home / "outside-moved")
        (home / "outside").symlink_to(home / "victim")

    monkeypatch.setattr(pathgrants, "pin", pin_then_swap)
    tool = _real_tool(home, [True])
    out = tool.run(command=f"echo planted > {home}/outside/x; true", write_paths=[str(home / "outside")])
    # bwrap won't mount over a name that is now a link: nothing runs, the other folder is untouched.
    assert not (home / "victim" / "x").exists()
    assert "[exit code 0]" not in out


# -- for real, under Seatbelt on macOS ---------------------------------------------------------

needs_seatbelt = pytest.mark.skipif(
    sys.platform != "darwin" or not os.path.exists("/usr/bin/sandbox-exec"), reason="needs macOS's sandbox-exec"
)


@needs_seatbelt
def test_real_seatbelt_opens_only_the_approved_folder(home):
    tool = _real_tool(home, [True])
    out = tool.run(
        command=f"echo ok > {home}/outside/a.txt; echo no > {home}/other.txt; true",
        write_paths=[str(home / "outside")],
    )
    assert (home / "outside" / "a.txt").read_text() == "ok\n", out
    assert not (home / "other.txt").exists()


@needs_seatbelt
def test_real_seatbelt_swap_to_a_link_after_pin_writes_nowhere_else(home, monkeypatch):
    real_pin = pathgrants.pin
    (home / "victim").mkdir()

    def pin_then_swap(grants, keep_fds):
        real_pin(grants, keep_fds)
        (home / "outside").rename(home / "outside-moved")
        (home / "outside").symlink_to(home / "victim")

    monkeypatch.setattr(pathgrants, "pin", pin_then_swap)
    tool = _real_tool(home, [True])
    tool.run(command=f"echo planted > {home}/outside/x; true", write_paths=[str(home / "outside")])
    # Seatbelt checks the real path written to (victim), which was never approved.
    assert not (home / "victim" / "x").exists()


@needs_seatbelt
def test_real_seatbelt_a_link_inside_the_project_does_not_lead_out(home):
    """The plain sandbox, no grants: a link made inside the project that points outside it
    must not let a write through."""
    (home / "victim").mkdir()
    tool = _real_tool(home, [])
    out = tool.run(command=f"ln -s {home}/victim link && echo planted > link/x; true")
    assert not (home / "victim" / "x").exists(), out


@posix_only
def test_seatbelt_profile_uses_the_approved_path_not_where_a_new_link_leads(home):
    grant = _check(str(home / "outside"), home)
    (home / "outside").rename(home / "moved")
    (home / "outside").symlink_to(home / ".ssh")
    argv = build_seatbelt_argv("/usr/bin/sandbox-exec", "ls", home / "proj", grants=[grant])
    profile = argv[argv.index("-p") + 1]
    assert f'(allow file-write* (subpath "{grant.path}"))' in profile
    assert f'(allow file-write* (subpath "{os.path.realpath(home / ".ssh")}"))' not in profile


def test_private_tmp_hint(tmp_path):
    ws = Path("/home/u/proj")
    hint = pathgrants.private_tmp_hint("echo x > /tmp/out/a.txt", "sh: cannot create /tmp/out/a.txt: Directory nonexistent", ws, [], True)
    assert "/tmp/out/a.txt" in hint and "write_paths" in hint
    assert "write_paths" not in pathgrants.private_tmp_hint("cp a /tmp/b", "", ws, [], False)
    # In the project, or in a folder approved for this command: nothing to say.
    assert pathgrants.private_tmp_hint("touch /tmp/ws/a", "", Path("/tmp/ws"), [], True) == ""
    grant = pathgrants.PathGrant(requested="/tmp/out", path=Path("/tmp/out"))
    assert pathgrants.private_tmp_hint("touch /tmp/out/a", "", ws, [grant], True) == ""
    # After a command that worked, temporary paths a tool printed don't count.
    assert pathgrants.private_tmp_hint("pytest", "rootdir: /tmp/pytest-1/x", ws, [], True, failed=False) == ""
    assert pathgrants.private_tmp_hint("pytest", "E   /tmp/pytest-1/x missing", ws, [], True) != ""
    assert pathgrants.private_tmp_hint("ls ~/tmp/x ./tmp/y", "", ws, [], True) == ""


@needs_bwrap
def test_real_bwrap_says_its_tmp_is_not_the_real_one(home):
    import tempfile

    real = Path(tempfile.mkdtemp(prefix="quark-realtmp-", dir="/tmp"))
    try:
        tool = _real_tool(home, [True])
        out = tool.run(command=f"echo x > {real}/a.txt")
        assert not (real / "a.txt").exists() and "write_paths" in out and "/tmp" in out
        out = tool.run(command=f"echo x > {real}/a.txt", write_paths=[str(real)])
        assert (real / "a.txt").read_text() == "x\n" and "not the real one" not in out
    finally:
        shutil.rmtree(real, ignore_errors=True)
