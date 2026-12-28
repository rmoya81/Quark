"""Background tasks (quark/tasks.py) against hostile work: what the strict review found."""

from __future__ import annotations

from pathlib import Path

import pytest

from quark.tools.sandbox import _secret_paths, find_sandbox
from quark.tools.shell import RunShellTool


def _home(tmp_path):
    home = tmp_path / "home"
    quark = home / ".quark"
    worktree = quark / "tasks" / "proj-12345678" / "fix-login"
    worktree.mkdir(parents=True)
    (quark / ".env").write_text("OPENAI_API_KEY=sk-secret\n")
    (quark / "web-token").write_text("W" * 43)
    other = quark / "tasks" / "proj-12345678" / "other-task"
    other.mkdir()
    (other / "notes.txt").write_text("another task's work\n")
    return home, quark, worktree


def test_a_task_worktree_inside_quark_still_hides_quarks_secrets(tmp_path):
    home, quark, worktree = _home(tmp_path)
    dirs, files = _secret_paths(worktree, home)
    hidden = {str(p) for p in [*dirs, *files]}
    assert str(quark / ".env") in hidden and str(quark / "web-token") in hidden
    assert str(quark / "tasks" / "proj-12345678" / "other-task") in hidden
    # …but never the worktree or a folder above it, which would hide the work itself.
    assert not any(str(worktree).startswith(p) and str(worktree) != p for p in hidden if p in str(worktree))
    assert str(worktree) not in hidden


@pytest.mark.skipif(find_sandbox() is None or find_sandbox()[0] != "bwrap", reason="needs bwrap")
def test_a_sandboxed_command_in_a_task_cant_read_the_keys(monkeypatch):
    # Not under /tmp: the sandbox gives commands a /tmp of their own, which would hide it anyway.
    import shutil
    import uuid

    base = Path.home() / f".quark-review-{uuid.uuid4().hex[:8]}"
    try:
        base.mkdir()
    except OSError:
        pytest.skip("the home folder isn't writable")
    try:
        _sandboxed_read(base, monkeypatch)
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _sandboxed_read(tmp_path, monkeypatch):
    home, quark, worktree = _home(tmp_path)
    monkeypatch.setenv("HOME", str(home))
    out = RunShellTool(worktree, confirm=lambda c: True, sandbox=True).run(
        command=f"cat {quark}/.env {quark}/web-token; echo work > made.txt; cat made.txt"
    )
    assert "sk-secret" not in out and "WWWW" not in out
    assert "work" in out and (worktree / "made.txt").read_text() == "work\n"
