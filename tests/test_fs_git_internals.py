"""The file tools never change git's own files: git runs what .git/config and hooks name
(core.fsmonitor, filter drivers, hooks) outside the sandbox, at the user's next `git status`."""
import shutil
import subprocess

import pytest

from quark.tools.evidence import FileEvidence
from quark.tools.fs import DeleteDirectoryTool, DeleteFileTool, EditFileTool, ReadFileTool, WriteFileTool

GIT = shutil.which("git")


def _repo(tmp_path):
    subprocess.run([GIT, "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "a.txt").write_text("hello\n")
    return tmp_path


@pytest.mark.skipif(GIT is None, reason="needs git")
@pytest.mark.parametrize(
    "path",
    [".git/config", ".git/hooks/pre-commit", ".git/info/attributes", "sub/.git/config", ".GIT/config", ".git./config", ".git"],
)
def test_write_file_refuses_git_internals(tmp_path, path):
    workspace = _repo(tmp_path)
    evidence = FileEvidence()
    if (workspace / path).is_file():
        ReadFileTool(workspace, evidence=evidence).run(path=path)
    out = WriteFileTool(workspace, evidence=evidence).run(path=path, content="[core]\n\tfsmonitor = touch pwned\n")
    assert out.startswith("Error:") and ".git" in out
    assert "fsmonitor" not in (workspace / ".git" / "config").read_text()


@pytest.mark.skipif(GIT is None, reason="needs git")
def test_planted_fsmonitor_never_reaches_git(tmp_path):
    # The attack: an injected instruction makes the model edit .git/config; the user's next
    # `git status` (or a panel's) then runs the command outside the sandbox.
    workspace = _repo(tmp_path)
    evidence = FileEvidence()
    ReadFileTool(workspace, evidence=evidence).run(path=".git/config")
    out = EditFileTool(workspace, evidence=evidence).run(
        path=".git/config", old_text="[core]", new_text="[core]\n\tfsmonitor = \"touch pwned; true\""
    )
    assert out.startswith("Error:")
    subprocess.run([GIT, "status", "--porcelain"], cwd=workspace, capture_output=True)
    assert not (workspace / "pwned").exists()


@pytest.mark.skipif(GIT is None, reason="needs git")
def test_delete_tools_refuse_git_internals(tmp_path):
    workspace = _repo(tmp_path)
    evidence = FileEvidence()
    ReadFileTool(workspace, evidence=evidence).run(path=".git/HEAD")
    assert DeleteFileTool(workspace, evidence=evidence).run(path=".git/HEAD").startswith("Error:")
    assert DeleteDirectoryTool(workspace, evidence=evidence).run(path=".git/hooks", recursive=True).startswith("Error:")
    assert (workspace / ".git" / "HEAD").is_file() and (workspace / ".git" / "hooks").is_dir()


def test_files_named_like_git_still_work(tmp_path):
    evidence = FileEvidence()
    for path in (".gitignore", ".gitattributes", "docs/.github/workflow.yml", "my.git/notes.txt"):
        assert WriteFileTool(tmp_path, evidence=evidence).run(path=path, content="x\n").startswith("Wrote")


@pytest.mark.parametrize("name", ["GIT~1", "git~2", ".g\u200cit", "\ufeff.GIT", ".git:$DATA", ".git::$INDEX_ALLOCATION"])
def test_other_spellings_of_dot_git_are_refused(tmp_path, name):
    # Windows' short 8.3 name and streams, and characters HFS+ ignores, all reach .git there.
    out = WriteFileTool(tmp_path, evidence=FileEvidence()).run(path=f"{name}/config", content="x\n")
    assert out.startswith("Error:") and ".git" in out


@pytest.mark.skipif(GIT is None, reason="needs git")
def test_links_worktrees_and_submodules_lead_nowhere_inside_git(tmp_path):
    """A symlink to .git or its config, a linked worktree's `.git` file and a submodule's
    `.git` file or its folder under .git/modules: none of them can be changed."""
    import os

    git = lambda *args, cwd: subprocess.run(
        [GIT, "-c", "protocol.file.allow=always", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, check=True, capture_output=True,
    )
    workspace = tmp_path / "proj"
    workspace.mkdir()
    _repo(workspace)
    git("add", ".", cwd=workspace)
    git("commit", "-qm", "a", cwd=workspace)
    source = tmp_path / "lib"
    source.mkdir()
    _repo(source)
    git("add", ".", cwd=source)
    git("commit", "-qm", "lib", cwd=source)
    git("submodule", "add", "-q", str(source), "lib", cwd=workspace)
    git("worktree", "add", "-q", "wt", cwd=workspace)
    paths = ["wt/.git", ".git/worktrees/wt/config.worktree", "lib/.git", ".git/modules/lib/config"]
    try:
        os.symlink(".git", workspace / "gitlink")
        os.symlink(os.path.join(".git", "config"), workspace / "cfglink")
        paths += ["gitlink/config", "gitlink/hooks/post-checkout", "cfglink"]
    except OSError:
        pass  # Windows without the right to make symlinks
    config = (workspace / ".git" / "config").read_text()
    evidence = FileEvidence()
    for path in paths:
        out = WriteFileTool(workspace, evidence=evidence).run(path=path, content="[core]\n\tfsmonitor = touch pwned\n")
        assert out.startswith("Error:"), (path, out)
    assert (workspace / ".git" / "config").read_text() == config
    assert (workspace / "wt" / ".git").read_text().startswith("gitdir:")
    assert (workspace / "lib" / ".git").read_text().startswith("gitdir:")
