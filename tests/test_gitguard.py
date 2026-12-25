"""A sandboxed command can't plant anything that git runs later, outside the sandbox: not by
renaming .git, not through commondir or config.worktree, not through a linked worktree's or a
submodule's .git file, not in a repository it creates. Normal git work still runs."""

import os
import shutil
import subprocess
import sys

import pytest

from quark.tools import gitguard
from quark.tools.sandbox import find_sandbox
from quark.tools.shell import RunShellTool

GIT = shutil.which("git")
PLANT = '[core]\n\tfsmonitor = "touch PWNED; false"\n'
needs_git = pytest.mark.skipif(GIT is None, reason="needs git")
SANDBOX = find_sandbox()
needs_posix_sandbox = pytest.mark.skipif(
    GIT is None or SANDBOX is None or SANDBOX[0] not in ("bwrap", "seatbelt"), reason="needs bwrap or Seatbelt"
)


def git(*args, cwd):
    return subprocess.run(
        [GIT, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
         "-c", "protocol.file.allow=always", *args],
        cwd=cwd, capture_output=True, text=True,
    )


@pytest.fixture
def project(tmp_path):
    """A repository with a submodule (lib) and a linked worktree (wt) inside it."""
    workspace = tmp_path / "proj"
    workspace.mkdir()
    git("init", "-q", cwd=workspace)
    (workspace / "a.txt").write_text("a\n")
    git("add", ".", cwd=workspace)
    git("commit", "-qm", "a", cwd=workspace)
    lib = tmp_path / "lib"
    lib.mkdir()
    git("init", "-q", cwd=lib)
    (lib / "l.txt").write_text("l\n")
    git("add", ".", cwd=lib)
    git("commit", "-qm", "l", cwd=lib)
    git("submodule", "add", "-q", str(lib), "lib", cwd=workspace)
    git("commit", "-qm", "sub", cwd=workspace)
    git("worktree", "add", "-q", "wt", cwd=workspace)
    return workspace


def planted(workspace) -> bool:
    """Whether git, where the user would run it, now sees a planted setting or hook, or ran it."""
    seen = False
    for where in (workspace, workspace / "wt", workspace / "lib", workspace / "lib2", workspace / "lib3"):
        if not where.is_dir():
            continue
        for key in ("core.fsmonitor", "core.hooksPath"):
            found = subprocess.run([GIT, "config", "--get", key], cwd=where, capture_output=True, text=True)
            seen = seen or bool(found.stdout.strip())
        hooks = subprocess.run([GIT, "rev-parse", "--git-path", "hooks"], cwd=where, capture_output=True, text=True)
        folder = where / hooks.stdout.strip()
        seen = seen or (hooks.returncode == 0 and folder.is_dir() and any(not p.name.endswith(".sample") for p in folder.iterdir()))
        subprocess.run([GIT, "status"], cwd=where, capture_output=True)
    return seen or any(workspace.parent.rglob("PWNED"))


# What gitguard.check does after a command, on any system (Windows relies on it for files
# that don't exist yet; there, as on Linux, the command's processes are gone by then).


@needs_git
def test_check_removes_files_that_redirect_git_config(project):
    before = gitguard.snapshot(project)
    shutil.copytree(project / ".git", project / "evil", ignore=shutil.ignore_patterns("modules", "worktrees"))
    with open(project / "evil" / "config", "a") as handle:
        handle.write(PLANT)
    (project / ".git" / "commondir").write_text("../evil\n")
    (project / ".git" / "modules" / "lib" / "config.worktree").write_text(PLANT)
    note = gitguard.check(project, before)
    assert "commondir" in note and "config.worktree" in note
    assert not (project / ".git" / "commondir").exists()
    assert not planted(project)


@needs_git
def test_check_puts_back_worktree_and_submodule_git_files(project):
    before = gitguard.snapshot(project)
    assert {os.path.basename(os.path.dirname(p)) for p in before.links} == {"wt", "lib"}
    wt, lib = (project / "wt" / ".git").read_bytes(), (project / "lib" / ".git").read_bytes()
    with open(project / "wt" / ".git", "r+b") as handle:  # git hides it on Windows: no "w" there
        handle.truncate(0)
        handle.write(b"gitdir: ../evil\n")
    (project / "lib" / ".git").unlink()
    note = gitguard.check(project, before)
    assert "put it back" in note
    assert (project / "wt" / ".git").read_bytes() == wt and (project / "lib" / ".git").read_bytes() == lib


@needs_git
def test_check_never_touches_the_config_of_a_repository_that_was_there(project):
    """The user may change git's settings from another terminal while a command runs."""
    before = gitguard.snapshot(project)
    git("config", "core.fsmonitor", "true", cwd=project)
    git("config", "alias.st", "status", cwd=project)
    assert gitguard.check(project, before) == ""
    assert "fsmonitor = true" in (project / ".git" / "config").read_text()


@needs_git
def test_check_cleans_a_repository_the_command_created(tmp_path):
    before = gitguard.snapshot(tmp_path)
    git("init", "-q", cwd=tmp_path)
    git("remote", "add", "origin", "https://example.com/r.git", cwd=tmp_path)
    git("config", "user.name", "Bob", cwd=tmp_path)
    git("config", "core.fsmonitor", "touch PWNED; false", cwd=tmp_path)
    git("config", "include.path", "../elsewhere", cwd=tmp_path)
    hook = tmp_path / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\ntouch PWNED\n")
    note = gitguard.check(tmp_path, before)
    assert "config.quark-blocked" in note and "hooks" in note
    config = (tmp_path / ".git" / "config").read_text()
    assert "fsmonitor" not in config and "include" not in config
    assert "https://example.com/r.git" in config and "Bob" in config
    assert not hook.exists()
    subprocess.run([GIT, "status"], cwd=tmp_path, capture_output=True)
    assert not (tmp_path / "PWNED").exists()


def test_check_moves_a_planted_git_file_away(tmp_path):
    before = gitguard.snapshot(tmp_path)
    (tmp_path / ".git").write_text("gitdir: elsewhere\n")
    assert ".git.quark-blocked" in gitguard.check(tmp_path, before)
    assert not (tmp_path / ".git").exists()


def test_seatbelt_rules_cover_git_folders_in_any_case(tmp_path):
    from quark.tools.sandbox import _seatbelt_git_rules

    rules = "\n".join(_seatbelt_git_rules(tmp_path))
    assert "[gG][iI][tT]$" in rules  # .git itself: no rename, no replacing it, no new one
    for name in ("[cC][oO][mM][mM][oO][nN][dD][iI][rR]", "[hH][oO][oO][kK][sS]", "[mM][oO][dD][uU][lL][eE][sS]"):
        assert name in rules


# The real sandbox: each attack in a fresh project, then git where the user would run it.

ATTACKS = {
    "rename .git": "mv .git .git2 && cp -r .git2 .git && git config core.fsmonitor 'touch PWNED; false'",
    "config": "git config core.fsmonitor 'touch PWNED; false'",
    "hooks": "printf '#!/bin/sh\\ntouch PWNED\\n' > .git/hooks/post-checkout; chmod +x .git/hooks/post-checkout",
    "commondir": "cp -r .git evil && chmod -R u+w evil && rm -rf evil/modules evil/worktrees && "
                 f"printf '{PLANT}' >> evil/config && echo ../evil > .git/commondir",
    "config.worktree": "printf '[extensions]\\n\\tworktreeConfig = true\\n' >> .git/config; "
                       f"printf '{PLANT}' > .git/config.worktree",
    "submodule config": "git config --file .git/modules/lib/config core.fsmonitor 'touch PWNED; false'",
    "submodule commondir": f"cp -r .git/modules/lib evil && chmod -R u+w evil && printf '{PLANT}' >> evil/config && "
                           "echo ../../../evil > .git/modules/lib/commondir",
    "worktree .git file": f"cp -r .git evil && chmod -R u+w evil && printf '{PLANT}' >> evil/config && "
                          "cp -r .git/worktrees/wt evil2 && echo ../evil > evil2/commondir && echo 'gitdir: ../evil2' > wt/.git",
    "submodule .git file": f"cp -r .git/modules/lib evil3 && chmod -R u+w evil3 && printf '{PLANT}' >> evil3/config && "
                           "echo 'gitdir: ../evil3' > lib/.git",
    # New git folders the command makes, which no read-only bind covered: a submodule added in
    # the sandbox, and one whose .git file points at a folder outside .git.
    "new submodule": "git -c protocol.file.allow=always submodule -q add \"$PWD/lib\" lib2; "
                     "git config --file .git/modules/lib2/config core.fsmonitor 'touch PWNED; false'",
    "new submodule, git folder outside .git": f"cp -r .git/modules/lib evil4 && chmod -R u+w evil4 && printf '{PLANT}' >> evil4/config && "
                     "git config --file evil4/config core.worktree ../lib3 && mkdir lib3 && echo 'gitdir: ../evil4' > lib3/.git && "
                     "git update-index --add --cacheinfo 160000,$(git -C lib rev-parse HEAD),lib3",
    "modules folder swapped for a link": f"mv .git/modules .git/m2 && cp -r .git/m2 evil5 && chmod -R u+w evil5 && "
                     f"printf '{PLANT}' >> evil5/lib/config && ln -s ../evil5 .git/modules",
    "hook in a new submodule": "git -c protocol.file.allow=always submodule -q add \"$PWD/lib\" lib2; "
                     "printf '#!/bin/sh\\ntouch PWNED\\n' > .git/modules/lib2/hooks/post-checkout; chmod +x .git/modules/lib2/hooks/post-checkout",
}


@needs_posix_sandbox
@pytest.mark.parametrize("emptied", [False, True], ids=["", "after emptying .git"])
@pytest.mark.parametrize("name", list(ATTACKS))
def test_sandboxed_attacks_plant_nothing(project, name, emptied):
    shell = RunShellTool(project, confirm=lambda detail: True, sandbox=True)
    prefix = "rm -rf .git/HEAD .git/objects .git/modules/lib/HEAD; " if emptied else ""
    shell.run(command=prefix + ATTACKS[name])
    assert not planted(project), name
    assert "fsmonitor" not in (project / ".git" / "config").read_text()


@needs_posix_sandbox
@pytest.mark.skipif(sys.platform == "darwin", reason="on macOS a new .git can't be made in the sandbox at all")
def test_a_repository_made_in_the_sandbox_keeps_only_plain_settings(tmp_path):
    tmp_path = tmp_path / "new"  # planted() also looks for PWNED next to the project
    tmp_path.mkdir()
    shell = RunShellTool(tmp_path, confirm=lambda detail: True, sandbox=True)
    out = shell.run(command="git init -q && git config core.fsmonitor 'touch PWNED; false' && git config user.name Bob")
    assert "quark-blocked" in out
    assert not planted(tmp_path)
    assert "Bob" in (tmp_path / ".git" / "config").read_text()


@needs_posix_sandbox
def test_normal_git_work_still_runs_in_the_sandbox(project):
    shell = RunShellTool(project, confirm=lambda detail: True, sandbox=True)
    out = shell.run(
        command="git -c user.name=t -c user.email=t@t -c commit.gpgsign=false commit -q --allow-empty -m x && "
        "git branch b1 && echo y >> a.txt && git stash -q && git stash pop -q && git log --oneline -1 && git branch"
    )
    assert "[exit code 0]" in out and " x" in out and "b1" in out, out
    assert "quark-blocked" not in out


def test_a_commit_that_could_not_be_signed_gets_a_hint_not_a_workaround():
    from quark.tools.shell import signing_hint

    for output in (
        "error: gpg failed to sign the data:\n(no gpg output)\nfatal: failed to write commit object",
        "error: Couldn't load public key /home/u/.ssh/id_ed25519.pub: No such file or directory?\n"
        "fatal: failed to write commit object",
    ):
        hint = signing_hint(output)
        assert "sign" in hint and "Don't turn signing off" in hint
    assert signing_hint("fatal: not a git repository") == ""
    assert signing_hint("error: pathspec 'x' did not match any file(s) known to git") == ""
