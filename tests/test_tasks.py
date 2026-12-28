"""Background Momentum tasks (quark/tasks.py): branch and worktree, runner, merge, discard."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from quark import commands, config, tasks

SPAWNED: list[list[str]] = []  # the runners the tests' tasks would have started


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "home" / ".quark")
    monkeypatch.setattr(config, "load_saved_config", dict)
    for key, value in (("NAME", "Tester"), ("EMAIL", "tester@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{key}", value)
        monkeypatch.setenv(f"GIT_COMMITTER_{key}", value)
    root = tmp_path / "proj"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "commit.gpgsign", "false")
    (root / "app.py").write_text("def add(a, b):\n    return a - b\n\n\nNAME = 'app'\n")
    (root / "notes.txt").write_text("one\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "first")
    spawned = SPAWNED
    spawned.clear()

    class Runner:
        pid = 999999

    def fake_spawn(argv, log, stdout=None):
        spawned.append(argv)
        return Runner()

    monkeypatch.setattr(tasks, "_spawn", fake_spawn)
    return root


def finish(monkeypatch, top: Path, name: str, edit, summary="Fixed add.\n\n— Momentum: check passed · 3 steps", code=0):
    """Runs the runner with a stand-in for the task's `quark chat --json`."""
    task = tasks.load(top, name)

    class Child:
        pid = 999998

        def wait(self):
            return code

        def terminate(self):
            pass

    def child_spawn(argv, log, stdout=None):
        assert argv[argv.index("--workspace") + 1] == task["workspace"]
        assert "--momentum" in argv and argv[-1] == task["message"]
        edit(Path(task["worktree"]))
        if code == 0:
            stdout.write(json.dumps({"type": "tool_start", "label": "Edit app.py"}) + "\n")
            stdout.write(json.dumps({"type": "result", "text": summary}) + "\n")
        else:
            stdout.write(json.dumps({"type": "error", "message": "model unreachable"}) + "\n")
        return Child()

    monkeypatch.setattr(tasks, "_spawn", child_spawn)
    monkeypatch.setattr(tasks, "_slot_free", lambda top_, name_: tasks.update(top_, name_, status="running") and True)
    assert tasks.run(top, name, task["runner_token"]) == 0
    return tasks.load(top, name)


def fix_add(worktree: Path) -> None:
    path = worktree / "app.py"
    path.write_text(path.read_text().replace("a - b", "a + b"))


def test_forwarded_options_keep_the_model_and_drop_what_a_task_sets_itself():
    argv = ["--provider", "ollama", "--session", "x", "--workspace=/w", "--momentum", "--model", "m", "task", "start", "go"]
    assert tasks.forwarded_options(argv) == ["--provider", "ollama", "--model", "m"]
    assert tasks.forwarded_options(["task", "list"]) == []


def test_start_makes_a_branch_and_worktree_and_launches_a_runner(repo):
    task = tasks.start(repo, "Fix the add function in app.py", None, ["--model", "m"])
    assert task["name"] == "fix-the-add-function"
    assert task["branch"] == "quark/fix-the-add-function"
    assert Path(task["worktree"]).is_dir() and not Path(task["worktree"]).is_relative_to(repo)
    assert git(repo, "rev-parse", "--verify", "quark/fix-the-add-function")
    assert task["status"] == "queued" and task["snapshot"] is None
    runner = SPAWNED[-1]
    assert runner[-6:-4] == ["_run", task["name"]] and runner[-1] == task["runner_token"]
    # A second task from the same words gets its own name.
    assert tasks.start(repo, "Fix the add function in app.py", None, [])["name"] == "fix-the-add-function-2"


def test_a_finished_task_is_committed_on_its_branch_and_merged_into_yours(repo, monkeypatch):
    task = tasks.start(repo, "fix add", "fix", [])
    done = finish(monkeypatch, repo, "fix", fix_add)
    assert done["status"] == "done" and done["files"] == ["app.py"]
    assert git(repo, "log", "-1", "--format=%s", "quark/fix") == "Fixed add."
    assert "a - b" in (repo / "app.py").read_text()  # your copy untouched until you merge
    assert "fix: done" in tasks.describe(done) and "git push -u origin quark/fix" in tasks.describe(done)
    assert "+    return a + b" in tasks.diff(done)
    message = tasks.merge(repo, "fix")
    assert message.startswith("Merged quark/fix")
    assert "a + b" in (repo / "app.py").read_text()
    assert not Path(task["worktree"]).exists()
    assert "quark/fix" not in git(repo, "branch")
    assert tasks.load(repo, "fix")["status"] == "merged"


def test_a_conflict_merges_nothing(repo, monkeypatch):
    tasks.start(repo, "fix add", "fix", [])
    finish(monkeypatch, repo, "fix", fix_add)
    (repo / "app.py").write_text("def add(a, b):\n    return b - a\n\n\nNAME = 'app'\n")
    git(repo, "commit", "-qam", "mine")
    with pytest.raises(tasks.TaskError, match="app.py"):
        tasks.merge(repo, "fix")
    assert "b - a" in (repo / "app.py").read_text()
    assert git(repo, "status", "--porcelain") == ""
    assert not (repo / ".git" / "MERGE_HEAD").exists()
    assert tasks.load(repo, "fix")["status"] == "done"


def test_uncommitted_changes_go_with_the_task_and_only_its_own_work_comes_back(repo, monkeypatch):
    (repo / "notes.txt").write_text("one\ntwo\n")  # yours, not committed
    task = tasks.start(repo, "fix add", "fix", [])
    assert task["copied"] == 1 and task["snapshot"]
    assert (Path(task["worktree"]) / "notes.txt").read_text() == "one\ntwo\n"
    finish(monkeypatch, repo, "fix", fix_add)
    (repo / "app.py").write_text((repo / "app.py").read_text().replace("NAME = 'app'", "NAME = 'mine'"))
    message = tasks.merge(repo, "fix")
    assert "not committed" in message
    assert (repo / "app.py").read_text() == "def add(a, b):\n    return a + b\n\n\nNAME = 'mine'\n"
    assert git(repo, "log", "--format=%s") == "first"  # nothing committed in your branch


def test_uncommitted_conflict_applies_nothing(repo, monkeypatch):
    (repo / "notes.txt").write_text("one\ntwo\n")
    tasks.start(repo, "fix add", "fix", [])

    def edit_both(worktree: Path) -> None:
        fix_add(worktree)
        (worktree / "notes.txt").write_text("one\nTHREE\n")

    finish(monkeypatch, repo, "fix", edit_both)
    (repo / "notes.txt").write_text("one\nfour\n")
    with pytest.raises(tasks.TaskError, match="notes.txt"):
        tasks.merge(repo, "fix")
    assert "a - b" in (repo / "app.py").read_text()  # all or nothing


def test_a_failed_run_keeps_its_work_on_the_branch(repo, monkeypatch):
    tasks.start(repo, "fix add", "fix", [])
    failed = finish(monkeypatch, repo, "fix", fix_add, code=1)
    assert failed["status"] == "failed" and "model unreachable" in failed["error"]
    assert failed["files"] == ["app.py"]
    with pytest.raises(tasks.TaskError, match="only a finished task"):
        tasks.merge(repo, "fix")
    assert "quark task resume fix" in tasks.describe(failed)


def test_a_runner_that_is_gone_shows_as_interrupted_and_can_be_resumed(repo):
    tasks.start(repo, "fix add", "fix", [])
    task = tasks.update(repo, "fix", status="running")
    assert tasks.status_of(task) == "interrupted"  # its PID isn't a runner of this task
    resumed = tasks.resume(repo, "fix", "carry on")
    assert resumed["message"] == "carry on" and resumed["status"] == "queued"


def test_processes_are_only_recognised_by_their_command_line():
    me = os.getpid()
    assert tasks.is_ours(me, "pytest")
    assert not tasks.is_ours(me, "quark task _run someone-else")
    assert not tasks.is_ours(None, "pytest")


def test_stop_a_task_whose_runner_is_gone(repo):
    tasks.start(repo, "fix add", "fix", [])
    stopped = tasks.stop_task(repo, "fix", wait=0)
    assert stopped["status"] == "stopped" and stopped["stop_requested"]


def test_the_number_of_tasks_at_once_is_limited(repo, monkeypatch):
    tasks.start(repo, "one", "one", [])
    tasks.start(repo, "two", "two", [])
    # "one" is running, with this test's own process standing in for its runner.
    tasks.update(repo, "one", status="running", runner_pid=os.getpid(), runner_token="pytest")
    monkeypatch.setattr(tasks, "parallel_limit", lambda: 1)
    assert not tasks._slot_free(repo, "two")
    monkeypatch.setattr(tasks, "parallel_limit", lambda: 2)
    assert tasks._slot_free(repo, "two")
    assert tasks.load(repo, "two")["status"] == "running"


def test_discard_removes_worktree_branch_and_record(repo):
    task = tasks.start(repo, "fix add", "fix", [])
    tasks.discard(repo, "fix")
    assert not Path(task["worktree"]).exists()
    assert "quark/fix" not in git(repo, "branch")
    assert tasks.all_tasks(repo) == []


def test_names_are_checked(repo):
    with pytest.raises(tasks.TaskError):
        tasks.start(repo, "x", "Bad Name", [])
    tasks.start(repo, "x", "dup", [])
    with pytest.raises(tasks.TaskError, match="already"):
        tasks.start(repo, "x", "dup", [])


def test_outside_git_a_task_says_why_it_cant_start(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / ".quark")
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(tasks.TaskError, match="git repository"):
        tasks.start(plain, "do it", None, [])


def test_slash_task_and_tasks(repo):
    class Agent:
        workspace = repo

        class provider:
            profile = "local"

    reply = commands.run_builtin_command(Agent(), "/task fix the add function")
    assert reply.startswith("Started task fix-the-add-function on branch quark/fix-the-add-function")
    assert tasks.load(repo, "fix-the-add-function")["options"] == ["--profile", "local"]
    listing = commands.run_builtin_command(Agent(), "/tasks")
    assert "fix-the-add-function" in listing
    assert "fix the add function" in commands.run_builtin_command(Agent(), "/tasks fix-the-add-function")


def test_a_new_task_with_an_old_name_starts_a_new_conversation(repo, monkeypatch, tmp_path):
    from quark import session

    monkeypatch.setattr(session, "SESSIONS_DIR", tmp_path / "sessions")
    task = tasks.start(repo, "fix add", "fix", [])
    saved = session.workspace_dir(Path(task["workspace"]))
    saved.mkdir(parents=True)
    (saved / "tarea-fix.json").write_text("{}")
    tasks.discard(repo, "fix")
    assert not saved.exists()
    saved.mkdir(parents=True)  # left over some other way
    tasks.start(repo, "fix add", "fix", [])
    assert not saved.exists()


def test_stopping_a_task_that_quark_web_runs_never_signals_quark_web(repo, monkeypatch):
    tasks.prepare(repo, "fix add", "fix", [])
    me = os.getpid()
    tasks.update(repo, "fix", status="running", runner="web", runner_pid=me, runner_token=tasks.command_line(me))
    monkeypatch.setattr(tasks, "_terminate", lambda pid: pytest.fail(f"signalled {pid}"))
    task = tasks.stop_task(repo, "fix", wait=0)
    assert task["stop_requested"] and task["status"] == "running"  # quark web sees it and cancels


def test_quark_web_lists_and_refuses_what_it_cant_do(repo, monkeypatch):
    for name in ("QUARK_SHELL_MODE", "QUARK_ALLOW_SHELL"):
        monkeypatch.delenv(name, raising=False)
    class Cores:
        cores: dict = {}

    web = tasks.WebTasks(Cores(), str(repo))
    assert web.listing() == {
        "tasks": [], "available": True, "parallel": 2, "workspace": str(repo.resolve()),
        "target": tasks.merge_target(repo.resolve()),
    }
    assert tasks.merge_target(repo.resolve())["branch"] == "main"
    assert web.api("/api/tasks/merge", '{"name": "nope"}')[0] == 409
    assert web.api("/api/tasks/start", "[]")[0] == 400
    monkeypatch.setattr(web, "launch", lambda task: task)
    status, body = web.api("/api/tasks/start", json.dumps({"text": "fix the add function"}))
    assert (status, body["task"]) == (202, "fix-the-add-function")
    assert "shell_mode" in body["note"]  # commands are off in this HOME: the page says how to turn them on
    shown = web.listing()["tasks"][0]
    assert shown["name"] == "fix-the-add-function" and shown["branch"] == "quark/fix-the-add-function"
    outside = tasks.WebTasks(Cores(), str(repo.parent))
    assert outside.listing()["available"] is False


def test_names_keep_the_base_letter_of_accents(repo):
    assert tasks.start(repo, "Añade la búsqueda rápida", None, [])["name"] == "anade-la-busqueda-rapida"


def test_new_caches_arent_copied_as_uncommitted_changes(repo):
    (repo / "__pycache__").mkdir()
    (repo / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"\0")
    (repo / ".pytest_cache").mkdir()
    (repo / ".pytest_cache" / "README.md").write_text("x")
    (repo / "new.py").write_text("y = 1\n")
    task = tasks.start(repo, "use the new file", None, [])
    worktree = Path(task["worktree"])
    assert (worktree / "new.py").exists()
    assert not (worktree / "__pycache__").exists() and not (worktree / ".pytest_cache").exists()


def test_with_commands_off_the_user_is_told_how_to_turn_them_on(repo, monkeypatch):
    monkeypatch.setattr(config, "load_saved_config", dict)
    monkeypatch.delenv("QUARK_SHELL_MODE", raising=False)
    monkeypatch.delenv("QUARK_ALLOW_SHELL", raising=False)
    assert "shell_mode" in tasks.shell_note([]) and "ask" in tasks.shell_note([])
    assert tasks.shell_note(["--shell-mode", "auto"]) is None


def test_the_merge_target_shows_the_home_folder_as_a_tilde(repo, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: repo.parent))
    assert tasks.merge_target(repo) == {"folder": "~" + os.sep + repo.name, "branch": "main"}
