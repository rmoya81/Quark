"""Background tasks (quark/tasks.py) against hostile work: what the strict review found."""

from __future__ import annotations

import os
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


# -- with a real repository (the fixtures of test_tasks.py)

from test_tasks import SPAWNED, finish, fix_add, git, repo  # noqa: E402,F401

from quark import tasks  # noqa: E402


def test_an_untracked_link_to_a_key_is_copied_as_a_link_not_as_the_key(repo, tmp_path):
    secret = tmp_path / "id_ed25519"
    secret.write_text("PRIVATE KEY\n")
    (repo / "key").symlink_to(secret)  # left by an earlier sandboxed command, say
    task = tasks.start(repo, "fix add", None, [])
    copied = Path(task["worktree"]) / "key"
    assert copied.is_symlink() and os.path.samefile(copied, secret)  # readlink adds \\?\ on Windows
    shown = git(repo, "show", f"{task['branch']}:key")
    assert "PRIVATE KEY" not in shown


def test_the_copy_never_writes_through_a_tracked_link(repo, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("keep me\n")
    (repo / "out").symlink_to(outside)
    git(repo, "add", "out")
    git(repo, "commit", "-qm", "a link")
    (repo / "out").unlink()
    (repo / "out").write_text("now a file\n")  # uncommitted: a link turned into a file
    task = tasks.start(repo, "fix add", None, [])
    assert outside.read_text() == "keep me\n"
    assert (Path(task["worktree"]) / "out").read_text() == "now a file\n"


@pytest.mark.parametrize("name", ["../../x", "..", "a/b", "-x", "", "A"])
def test_a_name_from_a_request_never_makes_a_path(repo, name):
    with pytest.raises(tasks.TaskError):
        tasks.load(repo, name)
    with pytest.raises(tasks.TaskError):
        tasks.discard(repo, name)


def test_a_request_starting_with_a_dash_stays_the_request(repo, monkeypatch):
    task = tasks.start(repo, "--plan the parser", None, [])
    argv = []

    class Child:
        pid = 1

        def wait(self):
            return 0

    def child_spawn(a, log, stdout=None):
        argv.extend(a)
        return Child()

    monkeypatch.setattr(tasks, "_spawn", child_spawn)
    monkeypatch.setattr(tasks, "_slot_free", lambda top_, name_: True)
    tasks.run(repo, task["name"], task["runner_token"])
    assert argv[-2:] == ["--", "--plan the parser"]
    from quark.cli import build_parser

    parsed = build_parser().parse_args(argv[argv.index("quark") + 1 :])
    assert parsed.message == ["--plan the parser"]


@pytest.mark.parametrize(
    "line",
    [
        "— Momentum: check `pytest` failed · 40 steps, 3m · stopped: the check still fails",
        "— Momentum: 40 steps, 9m · stopped: 40 steps",
        "— Momentum: blocked · 4 steps, 1m",
    ],
)
def test_a_run_momentum_didnt_finish_is_not_done(repo, monkeypatch, line):
    task = tasks.start(repo, "fix add", None, [])
    ended = finish(monkeypatch, repo, task["name"], fix_add, summary=f"Fixed add.\n\n{line}")
    assert ended["status"] == "failed" and "Momentum" in ended["error"]
    assert ended["files"] == ["app.py"]  # its work is kept on the branch, to resume


def test_a_finished_run_is_still_done(repo, monkeypatch):
    task = tasks.start(repo, "fix add", None, [])
    ended = finish(monkeypatch, repo, task["name"], fix_add)
    assert ended["status"] == "done"


def test_no_push_hint_for_a_branch_with_your_uncommitted_files(repo):
    (repo / "notes.txt").write_text("API_KEY=secret\n")
    task = tasks.start(repo, "fix add", None, [])
    assert "git push" not in tasks.push_hint(task)


def test_stop_never_touches_a_program_opened_on_the_working_copy(repo, monkeypatch):
    task = tasks.start(repo, "fix add", None, [])
    tasks.update(repo, task["name"], status="running", child_pid=4242)
    monkeypatch.setattr(tasks, "command_line", lambda pid: f"code {task['workspace']}" if pid == 4242 else None)
    killed = []
    monkeypatch.setattr(tasks, "_terminate", killed.append)
    tasks.stop_task(repo, task["name"], wait=0)
    assert killed == []
    line = f"python -m quark --momentum --workspace {task['workspace']} --session {task['session']} chat --json -- x"
    monkeypatch.setattr(tasks, "command_line", lambda pid: line if pid == 4242 else None)
    tasks.update(repo, task["name"], status="running")
    tasks.stop_task(repo, task["name"], wait=0)
    assert killed == [4242]


def test_merge_never_writes_through_a_link_in_your_copy(repo, monkeypatch, tmp_path):
    (repo / "notes.txt").write_text("two\n")  # uncommitted: the task starts from a snapshot
    task = tasks.start(repo, "fix add", None, [])
    finish(monkeypatch, repo, task["name"], lambda w: (w / "app.py").write_text("changed\n"))
    outside = tmp_path / "elsewhere.py"
    outside.write_text((repo / "app.py").read_text())  # the same text: "unchanged" seen through the link
    (repo / "app.py").unlink()
    (repo / "app.py").symlink_to(outside)
    with pytest.raises(tasks.TaskError):
        tasks.merge(repo, task["name"])
    assert outside.read_text() != "changed\n"


def test_merging_drops_the_tasks_package_cache(repo, monkeypatch, tmp_path):
    from quark.tools.shell import isolated_cache_dir

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    task = tasks.start(repo, "fix add", None, [])
    cache = isolated_cache_dir(Path(task["workspace"]))
    (cache / "pip").mkdir(parents=True)
    (cache / "pip" / "planted.whl").write_text("x")
    finish(monkeypatch, repo, task["name"], fix_add)
    tasks.merge(repo, task["name"])
    assert not cache.exists()
