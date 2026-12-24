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
