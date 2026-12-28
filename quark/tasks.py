"""Background tasks: Momentum working on its own branch while you go on with yours.

    quark task start "make the parser accept tabs"     # --name parser-tabs
    quark task list
    quark task show parser-tabs                        # status, summary, files; --diff for the diff
    quark task stop parser-tabs / resume parser-tabs ["also handle CRLF"]
    quark task merge parser-tabs                       # into your current branch
    quark task discard parser-tabs                     # worktree and branch, after asking

Each task is a git worktree on a new branch `quark/<name>`, made from your current HEAD plus
your uncommitted changes, under ~/.quark/tasks/<project>/<name>. A runner process waits for a
free slot ("tasks": {"parallel": 2} in ~/.quark/config.json), runs one Momentum turn there
with `quark chat --json` (the global options given before `task`, such as --model, go with
it), and commits what changed on the task's branch. Nothing reaches your working copy until
`quark task merge`; nothing is pushed anywhere (`show` prints the push command).

Processes are only ever stopped by a PID whose command line is checked first. There is nobody
at the terminal to approve a step, so, as in `quark chat --json`, a step that would ask is
refused and the model is told so, except commands that run in the sandbox, as in Momentum (pass
e.g. `--shell-mode auto` before `task` to allow the rest).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from . import config

BRANCH_PREFIX = "quark/"
SESSION_PREFIX = "tarea-"
DEFAULT_PARALLEL = 2
ACTIVE = ("queued", "running")
POLL_SECONDS = 2.0
# Global options a task sets itself: dropped from the ones forwarded to it.
OWN_OPTIONS = {"--workspace": 1, "--session": 1, "--momentum": 0, "--plan": 0}
CACHE_GLOBS = ("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis")


class TaskError(Exception):
    """Something the person can fix: said in one line, no traceback."""


# -- where things live


def tasks_root() -> Path:
    return config.CONFIG_DIR / "tasks"


def _git(args: list[str], cwd: Path, check: bool = False) -> subprocess.CompletedProcess:
    from .config import subprocess_env

    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=subprocess_env(), check=False)
    if check and done.returncode != 0:
        raise TaskError((done.stderr or done.stdout).strip() or f"git {args[0]} failed")
    return done


def repo_top(workspace: Path) -> Path:
    found = _git(["rev-parse", "--show-toplevel"], workspace)
    if found.returncode != 0:
        raise TaskError(
            "Background tasks need a git repository (each task works on its own branch). "
            "Run `git init` and make a first commit, or use --momentum in a normal chat."
        )
    top = Path(found.stdout.strip()).resolve()
    if _git(["rev-parse", "--verify", "-q", "HEAD"], top).returncode != 0:
        raise TaskError("This repository has no commit yet: make a first commit, then start the task.")
    return top


def project_dir(top: Path) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", top.name.lower()).strip("-") or "project"
    return tasks_root() / f"{slug}-{hashlib.sha1(str(top).encode()).hexdigest()[:8]}"


NAME_PATTERN = r"[a-z0-9][a-z0-9-]{0,39}"


def record_path(top: Path, name: str) -> Path:
    # A name from a request (the web API, a Telegram button) never makes a path elsewhere.
    if not re.fullmatch(NAME_PATTERN, name or ""):
        raise TaskError(f"No task named {name!r} in this project (see `quark task list`).")
    return project_dir(top) / f"{name}.json"


def load(top: Path, name: str) -> dict:
    try:
        data = json.loads(record_path(top, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise TaskError(f"No task named {name} in this project (see `quark task list`).") from None
    return data


def save(task: dict) -> None:
    path = record_path(Path(task["project"]), task["name"])
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp.write_text(json.dumps(task, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temp, path)


def update(top: Path, name: str, **fields) -> dict:
    task = load(top, name)
    task.update(fields)
    save(task)
    return task


def all_tasks(top: Path | None = None) -> list[dict]:
    """The tasks of one project (or of every project), newest first."""
    folders = [project_dir(top)] if top is not None else sorted(p for p in tasks_root().glob("*") if p.is_dir())
    found = []
    for folder in folders:
        for path in folder.glob("*.json"):
            try:
                task = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(task, dict) and task.get("name"):
                found.append(task)
    return sorted(found, key=lambda t: t.get("created", 0), reverse=True)


# -- processes, stopped only after checking who they are


def command_line(pid: int) -> str | None:
    """The command line of process `pid`, or None when there's no such process (or it can't
    be read)."""
    if not pid or pid <= 0:
        return None
    if sys.platform == "win32":
        shown = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine",
            ],
            capture_output=True, text=True, check=False,
        )
        return shown.stdout.strip() or None
    proc = Path(f"/proc/{int(pid)}/cmdline")
    if proc.parent.exists():
        try:
            return proc.read_bytes().replace(b"\0", b" ").decode(errors="replace").strip() or None
        except OSError:
            return None
    shown = subprocess.run(["ps", "-o", "command=", "-p", str(int(pid))], capture_output=True, text=True, check=False)
    return shown.stdout.strip() or None


def is_ours(pid: int | None, token: str | None) -> bool:
    """True when process `pid` is alive and its command line carries `token`, so a PID the
    system has since given to another program is never touched."""
    if not pid or not token:
        return False
    line = command_line(pid)
    return bool(line) and token in line


def _child_is_ours(task: dict) -> bool:
    """The task's `quark chat` carries no token of its own: its command line must name both its
    working copy and its session, so an editor opened on that folder (which may since have
    been given the PID) is never stopped."""
    pid = task.get("child_pid")
    line = command_line(pid) if pid else None
    if not line or not task.get("workspace") or not task.get("session"):
        return False
    return task["workspace"] in line and f"--session {task['session']}" in line and "quark" in line


def _terminate(pid: int) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True, check=False)
        else:
            os.kill(int(pid), signal.SIGTERM)
    except OSError:
        pass


def status_of(task: dict) -> str:
    """The stored status, except that a queued or running task whose runner is gone (the
    computer restarted, the process was killed) shows as interrupted."""
    status = task.get("status", "queued")
    if status in ACTIVE and not is_ours(task.get("runner_pid"), task.get("runner_token")):
        return "interrupted"
    return status


# -- names


def _slug(text: str, words: int = 4) -> str:
    import unicodedata

    # "Añade la búsqueda" -> anade-la-busqueda: letters with accents keep their base letter.
    plain = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode("ascii")
    picked = re.findall(r"[a-z0-9]+", plain)[:words]
    return "-".join(picked)[:40].strip("-") or "task"


def check_name(top: Path, name: str) -> str:
    if not re.fullmatch(NAME_PATTERN, name or ""):
        raise TaskError("A task name is 1 to 40 lowercase letters, digits and dashes, starting with a letter or digit.")
    if _git(["check-ref-format", "--branch", BRANCH_PREFIX + name], top).returncode != 0:
        raise TaskError(f"{BRANCH_PREFIX}{name} isn't a valid branch name.")
    return name


def _taken(top: Path, name: str) -> bool:
    return record_path(top, name).exists() or (
        _git(["rev-parse", "--verify", "-q", f"refs/heads/{BRANCH_PREFIX}{name}"], top).returncode == 0
    )


def pick_name(top: Path, prompt: str, wanted: str | None) -> str:
    if wanted:
        name = check_name(top, wanted)
        if _taken(top, name):
            raise TaskError(f"There's already a task or branch named {BRANCH_PREFIX}{name}: pick another --name.")
        return name
    base = check_name(top, _slug(prompt))
    name, n = base, 2
    while _taken(top, name):
        name, n = f"{base[:36]}-{n}", n + 1
    return name


# -- options forwarded to the task's own `quark chat`


def forwarded_options(argv: list[str] | None) -> list[str]:
    """The global options given before `task` (provider, model, limits...), without those a
    task sets itself."""
    argv = list(argv or [])
    if "task" not in argv:
        return []
    return global_options(argv, "task")


def global_options(argv: list[str] | None, command: str | None) -> list[str]:
    """The options in `argv` before the subcommand `command` (all of them when there's none),
    without those a task sets itself."""
    argv = list(argv or [])
    head = argv[: argv.index(command)] if command and command in argv else argv
    kept, skip = [], 0
    for item in head:
        if skip:
            skip -= 1
            continue
        option = item.split("=", 1)[0]
        if option in OWN_OPTIONS:
            skip = OWN_OPTIONS[option] if "=" not in item else 0
            continue
        kept.append(item)
    return kept


def parallel_limit() -> int:
    raw = (config.load_saved_config().get("tasks") or {}).get("parallel", DEFAULT_PARALLEL)
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_PARALLEL


# -- starting


def _spawn(argv: list[str], log: Path, stdout=None) -> subprocess.Popen:
    log.parent.mkdir(parents=True, exist_ok=True)
    options: dict = {}
    if sys.platform == "win32":
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "DETACHED_PROCESS", 0)
    else:
        options["start_new_session"] = True
    with open(log, "ab") as err:
        return subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=stdout or err, stderr=err, close_fds=True, **options
        )


def _start_runner(task: dict) -> dict:
    token = secrets.token_hex(8)
    top = Path(task["project"])
    log = project_dir(top) / f"{task['name']}.log"
    runner = _spawn(
        [sys.executable, "-m", "quark", "task", "_run", task["name"], "--project", str(top), "--token", token],
        log,
    )
    task.update(status="queued", runner="process", runner_pid=runner.pid, runner_token=token, stop_requested=False, error="")
    save(task)
    return task


def start(workspace: Path, prompt: str, name: str | None, options: list[str]) -> dict:
    return _start_runner(prepare(workspace, prompt, name, options))


def prepare(workspace: Path, prompt: str, name: str | None, options: list[str]) -> dict:
    """The task's branch, worktree and record, not started yet."""
    prompt = prompt.strip()
    if not prompt:
        raise TaskError('Say what the task should do: quark task start "make the parser accept tabs"')
    workspace = workspace.resolve()
    top = repo_top(workspace)
    name = pick_name(top, prompt, name)
    branch = BRANCH_PREFIX + name
    worktree = project_dir(top) / name
    worktree.parent.mkdir(parents=True, exist_ok=True)
    base = _git(["rev-parse", "HEAD"], top, check=True).stdout.strip()
    _git(["worktree", "add", "-q", "-b", branch, str(worktree), "HEAD"], top, check=True)
    relative = workspace.relative_to(top) if workspace != top and workspace.is_relative_to(top) else Path()
    _forget_conversation(worktree / relative)  # left by an earlier task of this name

    from .tools.subagent import copy_uncommitted

    unreadable: list[str] = []
    copied = copy_uncommitted(top, worktree, unreadable)
    snapshot = None
    if copied:
        # Your uncommitted changes, as the task's starting point. Merging applies only what the
        # task did on top of them, so this commit never lands in your branch.
        _git(["add", "-A"], worktree)
        _commit(worktree, "Uncommitted changes when the task started", quark_identity=True)
        snapshot = _git(["rev-parse", "HEAD"], worktree, check=True).stdout.strip()
    task = {
        "name": name,
        "project": str(top),
        "workspace": str(worktree / relative),
        "worktree": str(worktree),
        "branch": branch,
        "session": SESSION_PREFIX + name,
        "prompt": prompt,
        "message": prompt,
        "options": options,
        "base": base,
        "snapshot": snapshot,
        "copied": len(copied),
        "unreadable": unreadable,
        "created": time.time(),
        "runs": 0,
        "status": "queued",
    }
    save(task)
    return task


def resume(top: Path, name: str, message: str | None, web: "WebTasks | None" = None) -> dict:
    task = load(top, name)
    status = status_of(task)
    if status in ACTIVE:
        raise TaskError(f"{name} is still {status}.")
    if status in ("merged",):
        raise TaskError(f"{name} was already merged; start a new task for more work.")
    if not Path(task["worktree"]).is_dir():
        raise TaskError(f"{name}'s working copy is gone ({task['worktree']}).")
    task["message"] = (message or "").strip() or (
        "Continue the task from where you left off, and call goal with done when it is complete."
    )
    if web is not None:
        return web.launch(task)
    return _start_runner(task)


# -- the runner (`quark task _run`, started by start/resume, never by hand)


def _alive(task: dict) -> bool:
    return is_ours(task.get("runner_pid"), task.get("runner_token"))


def _slot_free(top: Path, name: str) -> bool:
    from .session import _lock_file, _unlock_file

    lock = tasks_root() / ".slots.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    handle = _lock_file(lock)
    try:
        running = [
            t for t in all_tasks() if t.get("status") == "running" and t.get("name") != name
            and is_ours(t.get("runner_pid"), t.get("runner_token"))
        ]
        if len(running) >= parallel_limit():
            return False
        update(top, name, status="running", started=time.time())
        return True
    finally:
        if handle is not None:
            _unlock_file(handle)


def _read_events(path: Path) -> list[dict]:
    events = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return events
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _commit(worktree: Path, message: str, quark_identity: bool = False) -> bool:
    _git(["add", "-A"], worktree)
    for cache in CACHE_GLOBS:
        _git(["reset", "-q", "--", f":(glob)**/{cache}/**"], worktree)
    if _git(["diff", "--cached", "--quiet"], worktree).returncode == 0:
        return False
    identity: list[str] = []
    if quark_identity or not _git(["config", "user.email"], worktree).stdout.strip():
        identity = ["-c", "user.name=Quark", "-c", "user.email=quark@localhost"]
    # Unsigned: you sign when you bring it into your branch, as with any other draft.
    done = subprocess.run(
        ["git", *identity, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-F", "-"],
        cwd=worktree, input=message, capture_output=True, text=True, check=False,
    )
    return done.returncode == 0


def changed_files(task: dict) -> list[str]:
    since = task.get("snapshot") or task["base"]
    shown = _git(["diff", "--name-only", "--no-renames", since, task["branch"]], Path(task["project"]))
    return [line for line in shown.stdout.splitlines() if line]


def _commit_message(task: dict, summary: str) -> str:
    first = next((line.strip() for line in summary.splitlines() if line.strip() and not line.startswith("—")), "")
    title = first[:72] if first else f"Quark task {task['name']}"
    return f"{title}\n\n{summary.strip()}\n\nTask: {task['prompt'][:2000]}\n"


def run(top: Path, name: str, token: str) -> int:
    task = load(top, name)
    if task.get("runner_token") != token:
        return 1  # a runner started earlier for this task, replaced since
    stop = {"asked": False, "child": None}

    def on_term(_signum, _frame):
        stop["asked"] = True
        if stop["child"] is not None:
            stop["child"].terminate()

    signal.signal(signal.SIGTERM, on_term)
    while not _slot_free(top, name):
        if stop["asked"] or load(top, name).get("stop_requested"):
            update(top, name, status="stopped", ended=time.time())
            return 0
        time.sleep(POLL_SECONDS)
    task = load(top, name)
    events_path = project_dir(top) / f"{name}.events.jsonl"
    argv = [
        sys.executable, "-m", "quark", *task.get("options", []), "--momentum",
        "--workspace", task["workspace"], "--session", task["session"], "chat", "--json", "--", task["message"],
    ]  # after "--": a request that starts with a dash ("-h", "--plan") is still the request
    with open(events_path, "w", encoding="utf-8") as out:
        child = _spawn(argv, project_dir(top) / f"{name}.log", stdout=out)
        stop["child"] = child
        update(top, name, child_pid=child.pid, runs=task.get("runs", 0) + 1)
        code = child.wait()
    events = _read_events(events_path)
    result = next((e for e in reversed(events) if e.get("type") == "result"), None)
    error = next((e.get("message", "") for e in reversed(events) if e.get("type") == "error"), "")
    refused = [e.get("question", "") for e in events if e.get("type") == "approval" and not e.get("approved")]
    summary = (result or {}).get("text", "") or ""
    unfinished = unfinished_reason(summary)
    finish(
        top, name, summary=summary, ok=code == 0 and result is not None and not unfinished,
        error=unfinished or error or f"the task's process ended with code {code}", stopped=stop["asked"], refused=refused,
    )
    return 0


def unfinished_reason(summary: str) -> str:
    """Why a run that ended normally didn't finish the task, from the line Momentum puts under
    the answer ("— Momentum: … · stopped: the check still fails", "· blocked"), or "". Without
    it a task that hit its step limit, or whose check still failed, showed as done."""
    from .momentum import NAME

    lines = [line.strip() for line in summary.strip().splitlines() if line.strip()]
    if not lines or not lines[-1].startswith(f"— {NAME}:"):
        return ""
    parts = [part.strip() for part in lines[-1][len(f"— {NAME}:"):].split(" · ")]
    stopped = next((part for part in parts if part.startswith("stopped: ")), None)
    if stopped:
        return "Momentum stopped before the end: " + stopped.removeprefix("stopped: ")
    if "blocked" in parts:
        return "Momentum is blocked: it needs something from you (see its last answer)"
    return ""


def finish(
    top: Path, name: str, *, summary: str, ok: bool, error: str = "", stopped: bool = False,
    refused: list[str] | None = None,
) -> dict:
    """Records how a run ended and commits what it changed on the task's branch."""
    task = load(top, name)
    fields: dict = {"ended": time.time(), "child_pid": None, "refused": (refused or [])[-10:]}
    if summary:
        fields["summary"] = summary
    worktree = Path(task["worktree"])
    if stopped or task.get("stop_requested"):
        fields["status"] = "stopped"
    elif ok:
        _commit(worktree, _commit_message(task, summary))
        fields["status"] = "done"
    else:
        # What it did so far is kept on the branch, so it can be looked at or resumed.
        _commit(worktree, f"Quark task {name}: work so far (the run failed)\n\n{error}\n")
        fields.update(status="failed", error=error)
    task.update(fields)
    task["files"] = changed_files(task)
    save(task)
    return task


# -- stopping, merging, discarding


def stop_task(top: Path, name: str, wait: float = 10.0) -> dict:
    task = update(top, name, stop_requested=True)
    if task.get("runner") == "web" and _alive(task):
        # `quark web` runs it: that process is never touched; it sees the request and cancels.
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and load(top, name).get("status") in ACTIVE:
            time.sleep(0.5)
        return load(top, name)
    child_alive = _child_is_ours(task)
    runner_alive = is_ours(task.get("runner_pid"), task.get("runner_token"))
    if child_alive:
        _terminate(task["child_pid"])
    if runner_alive and sys.platform != "win32":
        _terminate(task["runner_pid"])  # it notes the stop itself
    deadline = time.monotonic() + wait
    while runner_alive and time.monotonic() < deadline:
        if not is_ours(task.get("runner_pid"), task.get("runner_token")):
            break
        time.sleep(0.2)
    task = load(top, name)
    if task.get("status") in ACTIVE:
        task = update(top, name, status="stopped", ended=time.time())
    return task


def merge_target(top: Path) -> dict:
    """Where `merge` puts a task's work: the project folder (with ~ for the home folder) and the
    branch checked out there now (None when detached)."""
    folder = str(top)
    home = str(Path.home())
    if folder == home or folder.startswith(home + os.sep):
        folder = "~" + folder[len(home):]
    branch = _git(["symbolic-ref", "--quiet", "--short", "HEAD"], top).stdout.strip() or None
    return {"folder": folder, "branch": branch}


def merge(top: Path, name: str) -> str:
    task = load(top, name)
    status = status_of(task)
    if status != "done":
        raise TaskError(f"{name} is {status}: only a finished task can be merged (see `quark task show {name}`).")
    files = changed_files(task)
    if not files:
        _cleanup(task)
        update(top, name, status="merged", merged=time.time())
        return f"{name} changed nothing, so there was nothing to merge; its working copy is removed."
    if task.get("snapshot"):
        message = _apply_on_top(task, files)
    else:
        merged = _git(["merge", "--no-edit", task["branch"]], top)
        if merged.returncode != 0:
            conflicted = _git(["diff", "--name-only", "--diff-filter=U"], top).stdout.split()
            if conflicted:
                _git(["merge", "--abort"], top)
                raise TaskError(
                    "These files changed both here and in the task, so nothing was merged: "
                    + ", ".join(conflicted)
                    + f". Resolve it yourself with `git merge {task['branch']}`, or ask the task to "
                    f"adapt: quark task resume {name} \"rebase on the current branch\"."
                )
            raise TaskError((merged.stderr or merged.stdout).strip() or "git merge failed; nothing was changed.")
        message = f"Merged {task['branch']} into your current branch ({len(files)} files)."
    _cleanup(task)
    update(top, name, status="merged", merged=time.time())
    return message


def _blob(top: Path, ref: str, path: str) -> bytes | None:
    from .config import subprocess_env

    shown = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=top, capture_output=True, env=subprocess_env(), check=False)
    return shown.stdout if shown.returncode == 0 else None


def _apply_on_top(task: dict, files: list[str]) -> str:
    """The task started from uncommitted changes: apply what it did on top of them (a
    three-way merge per file) to the working copy, left uncommitted. All or nothing."""
    import tempfile

    top = Path(task["project"])
    plan: list[tuple[Path, bytes | None]] = []
    conflicts: list[str] = []
    real_top = Path(os.path.realpath(top))
    for name in files:
        base, theirs = _blob(top, task["snapshot"], name), _blob(top, task["branch"], name)
        target = top / name
        if target.is_symlink() or not Path(os.path.realpath(target.parent)).is_relative_to(real_top):
            conflicts.append(name)  # a link in your copy leads outside it: never written through
            continue
        ours = target.read_bytes() if target.is_file() else None
        if ours == theirs:
            continue
        if ours == base:
            plan.append((target, theirs))
            continue
        if None in (base, theirs, ours):
            conflicts.append(name)
            continue
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for label, data in (("ours", ours), ("base", base), ("theirs", theirs)):
                path = Path(folder) / label
                path.write_bytes(data)
                paths.append(str(path))
            joined = subprocess.run(["git", "merge-file", "-p", *paths], capture_output=True, check=False)
        if joined.returncode != 0:
            conflicts.append(name)
        else:
            plan.append((target, joined.stdout))
    if conflicts:
        raise TaskError(
            "These files changed both here and in the task, so nothing was applied: " + ", ".join(conflicts)
            + f". Compare with `git diff {task['snapshot']} {task['branch']}`."
        )
    for target, data in plan:
        if data is None:
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    return (
        f"Applied the task's changes to {len(plan)} files of your working copy, not committed (the task "
        "had started from your uncommitted changes)."
    )


def _cleanup(task: dict) -> None:
    import shutil

    from .tools.shell import isolated_cache_dir

    top = Path(task["project"])
    # Its package cache too: a later task of the same name gets the same folder, and so would
    # get packages the earlier one's commands put there.
    shutil.rmtree(isolated_cache_dir(Path(task["workspace"])), ignore_errors=True)
    _git(["worktree", "remove", "--force", task["worktree"]], top)
    if Path(task["worktree"]).exists():
        import shutil

        shutil.rmtree(task["worktree"], ignore_errors=True)
    _git(["worktree", "prune"], top)
    _git(["branch", "-D", task["branch"]], top)


def _forget_conversation(workspace: Path) -> None:
    """Deletes the saved conversation of a task's working copy, so a later task that gets the
    same name (and so the same folder) doesn't carry on an old one."""
    import shutil

    from .session import SESSIONS_DIR, workspace_dir

    folder = workspace_dir(workspace)
    if folder.parent == SESSIONS_DIR and folder.is_dir():
        shutil.rmtree(folder, ignore_errors=True)


def discard(top: Path, name: str) -> None:
    task = load(top, name)
    if status_of(task) in ACTIVE:
        raise TaskError(f"{name} is still working: `quark task stop {name}` first.")
    _forget_conversation(Path(task["workspace"]))
    import shutil

    from .tools.shell import isolated_cache_dir

    shutil.rmtree(isolated_cache_dir(Path(task["workspace"])), ignore_errors=True)  # its package cache
    _cleanup(task)
    folder = project_dir(top)
    for suffix in (".json", ".log", ".events.jsonl"):
        (folder / f"{name}{suffix}").unlink(missing_ok=True)


# -- showing


def _ago(moment: float | None) -> str:
    if not moment:
        return ""
    seconds = max(0, int(time.time() - moment))
    if seconds < 90:
        return f"{seconds}s ago"
    if seconds < 5400:
        return f"{seconds // 60} min ago"
    if seconds < 172800:
        return f"{seconds // 3600} h ago"
    return datetime.fromtimestamp(moment).astimezone().strftime("%Y-%m-%d")


def push_hint(task: dict) -> str:
    top = Path(task["project"])
    remote = _git(["remote", "get-url", "origin"], top).stdout.strip()
    if task.get("snapshot"):
        # Its branch starts with a commit of your uncommitted files (keys in an untracked file
        # included): pushing it publishes them. `merge` applies only the task's own changes.
        return f"  (don't push {task['branch']}: it also holds your uncommitted files from when it started; merge it instead)"
    lines = [f"  git push -u origin {task['branch']}"]
    found = re.match(r"(?:git@github\.com:|https://github\.com/)([^/]+/[^/]+?)(?:\.git)?$", remote)
    if found:
        lines.append(f"  then open https://github.com/{found.group(1)}/compare/{task['branch']}?expand=1")
    return "\n".join(lines)


def describe(task: dict, steps: int = 8) -> str:
    status = status_of(task)
    top = Path(task["project"])
    lines = [
        f"{task['name']}: {status}" + (f" ({_ago(task.get('ended') or task.get('started'))})" if status not in ACTIVE else ""),
        f"  asked: {task['prompt'][:300]}",
        f"  branch {task['branch']}, working copy {task['worktree']}",
    ]
    if task.get("copied"):
        lines.append(f"  started from your {task['copied']} uncommitted files")
    if status in ACTIVE or status == "interrupted":
        events = _read_events(project_dir(top) / f"{task['name']}.events.jsonl")
        shown = [e.get("label") or e.get("name") for e in events if e.get("type") == "tool_start"][-steps:]
        if shown:
            lines.append("  last steps:")
            lines += [f"    · {label}" for label in shown]
    if task.get("summary"):
        lines.append("  result:")
        lines += [f"    {line}" for line in task["summary"].strip().splitlines()[-20:]]
    if task.get("error"):
        lines.append(f"  error: {task['error']}")
    for question in task.get("refused") or []:
        lines.append(f"  refused (nobody to approve it): {question}")
    files = task.get("files") or []
    if files:
        lines.append(f"  files changed ({len(files)}): " + ", ".join(files[:12]) + (" …" if len(files) > 12 else ""))
    if status == "done":
        lines.append(f"  next: quark task show {task['name']} --diff · quark task merge {task['name']} · quark task discard {task['name']}")
        lines.append("  or open a pull request yourself:")
        lines.append(push_hint(task))
    elif status in ("stopped", "failed", "interrupted"):
        lines.append(f"  next: quark task resume {task['name']} [\"what to do\"] · quark task discard {task['name']}")
    return "\n".join(lines)


def diff(task: dict) -> str:
    since = task.get("snapshot") or task["base"]
    return _git(["diff", "--no-color", since, task["branch"]], Path(task["project"])).stdout


# -- command line


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser(
        "task",
        help="Run Momentum in the background on its own branch, then merge or discard its work.",
        description=__doc__.split("\n\n")[0] if __doc__ else None,
    )
    sub = parser.add_subparsers(dest="task_command", metavar="{start,list,show,stop,resume,merge,discard}")
    started = sub.add_parser("start", help="Start a task on a new branch quark/<name>.")
    started.add_argument("prompt", nargs="+", help="What the task should do.")
    started.add_argument("--name", default=None, help="Its name (default: from the first words).")
    listed = sub.add_parser("list", help="This project's tasks (the default).")
    listed.add_argument("--all", action="store_true", help="Every project's tasks.")
    shown = sub.add_parser("show", help="Status, last steps, result and changed files.")
    shown.add_argument("name")
    shown.add_argument("--diff", action="store_true", help="Print the task's whole diff.")
    stopped = sub.add_parser("stop", help="Stop it; its branch, working copy and conversation stay.")
    stopped.add_argument("name")
    resumed = sub.add_parser("resume", help="Run it again in its conversation, optionally with a message.")
    resumed.add_argument("name")
    resumed.add_argument("message", nargs="*")
    merged = sub.add_parser("merge", help="Bring a finished task's changes into your current branch.")
    merged.add_argument("name")
    dropped = sub.add_parser("discard", help="Delete its working copy and branch.")
    dropped.add_argument("name")
    dropped.add_argument("--yes", "-y", action="store_true", help="Don't ask first.")
    runner = sub.add_parser("_run")  # the background runner: started by start/resume
    runner.add_argument("name")
    runner.add_argument("--project", required=True)
    runner.add_argument("--token", required=True)


def _workspace(args) -> Path:
    return Path(getattr(args, "workspace", None) or os.getcwd()).expanduser()


def command(args) -> int:
    which = getattr(args, "task_command", None) or "list"
    try:
        if which == "_run":
            return run(Path(args.project), args.name, args.token)
        top = repo_top(_workspace(args))
        if which == "start":
            options = forwarded_options(getattr(args, "argv", None))
            task = start(_workspace(args), " ".join(args.prompt), args.name, options)
            print(f"Started {task['name']} on branch {task['branch']} (`quark task show {task['name']}`).")
            if task.get("copied"):
                print(f"It starts from your {task['copied']} uncommitted files too; yours stay as they are.")
            mode = _shell_mode(options)
            if mode == "off":
                print(f"Note: {SHELL_OFF_NOTE}")
            elif mode == "ask":
                print(
                    "Note: nobody is here to approve commands: those that run in the sandbox go ahead, the rest are refused. "
                    "To allow them for tasks, put e.g. --shell-mode auto before `task`."
                )
            return 0
        if which == "list":
            tasks = all_tasks(None if getattr(args, "all", False) else top)
            if not tasks:
                print('No tasks yet. Start one: quark task start "what to do"')
                return 0
            for task in tasks:
                status = status_of(task)
                files = len(task.get("files") or [])
                extra = f"{files} files" if status == "done" else ""
                print(f"{task['name']:<28} {status:<12} {_ago(task.get('created')):<12} {extra:<9} {task['prompt'][:50]}")
            return 0
        if which == "show":
            task = load(top, args.name)
            print(diff(task) if args.diff else describe(task))
            return 0
        if which == "stop":
            task = stop_task(top, args.name)
            print(f"{task['name']} is {status_of(task)}. Resume it with: quark task resume {task['name']}")
            return 0
        if which == "resume":
            task = resume(top, args.name, " ".join(args.message))
            print(f"{task['name']} is running again (`quark task show {task['name']}`).")
            return 0
        if which == "merge":
            print(merge(top, args.name))
            return 0
        if which == "discard":
            task = load(top, args.name)
            if not args.yes:
                if not sys.stdin.isatty():
                    raise TaskError("Add --yes to discard without being asked.")
                answer = input(f"Delete {task['branch']} and its working copy, with all its changes? [y/N] ")
                if answer.strip().lower() not in ("y", "yes", "s", "si", "sí"):
                    print("Kept.")
                    return 1
            discard(top, args.name)
            print(f"Discarded {args.name}.")
            return 0
    except TaskError as exc:
        print(f"quark task: {exc}", file=sys.stderr)
        return 1
    return 1


SHELL_OFF_NOTE = (
    "Commands are off (`shell_mode` isn't set), so this task can't run tests or builds and its check "
    "won't run. To let tasks run them in the sandbox, set \"shell_mode\": \"ask\" in ~/.quark/config.json "
    "(or put --shell-mode ask before `task`)."
)
SHELL_ASK_NOTE = "Nobody can approve its commands while it runs: those that run in the sandbox go ahead, the rest are refused."


def shell_note(options: list[str]) -> str | None:
    """What to tell the user when a task starts, about the commands it may run. Quark never turns
    commands on by itself: with them off, the task still edits files but can't check its work."""
    mode = _shell_mode(options)
    return SHELL_OFF_NOTE if mode == "off" else SHELL_ASK_NOTE if mode == "ask" else None


def _shell_mode(options: list[str]) -> str:
    for i, item in enumerate(options):
        if item.startswith("--shell-mode="):
            return item.split("=", 1)[1]
        if item == "--shell-mode" and i + 1 < len(options):
            return options[i + 1]
    try:
        return config.resolve_shell_mode()
    except ValueError:
        return "ask"


# -- run by `quark web`: each task in a core of its own


WEB_TIMEOUT = 6 * 3600.0  # seconds a task's turn may run in `quark web` before it counts as failed


class WebTasks:
    """Background tasks that `quark web` runs. Each one gets a core of its own (webui.Cores) on
    its worktree, so its permission questions reach the page and the phone like any other
    conversation's, a page can follow it live (its core id is in the listing), and a push says
    when it's done. Only in the folder `quark web` serves."""

    def __init__(self, cores, workspace: str):
        self.cores = cores
        self.workspace = workspace

    def top(self) -> Path:
        return repo_top(Path(self.workspace).expanduser())

    # -- HTTP: GET /api/tasks, GET /api/tasks/diff, POST /api/tasks/{start,stop,resume,merge,discard}

    def listing(self) -> dict:
        try:
            top = self.top()
        except TaskError as exc:
            return {"tasks": [], "available": False, "reason": str(exc)}
        shown = []
        for task in all_tasks(top)[:50]:
            status = status_of(task)
            core = task.get("core") if status in ACTIVE else None
            shown.append({
                "name": task["name"], "status": status, "prompt": task["prompt"][:500],
                "branch": task["branch"], "session": task["session"], "core": core,
                "summary": (task.get("summary") or "")[-4000:], "error": task.get("error") or "",
                "files": task.get("files") or [], "created": task.get("created"), "ended": task.get("ended"),
                "refused": task.get("refused") or [], "copied": task.get("copied", 0),
                "push": push_hint(task).strip() if status == "done" else "",
                "uncommitted": bool(task.get("snapshot")),
            })
        return {
            "tasks": shown, "available": True, "parallel": parallel_limit(), "workspace": str(top),
            "target": merge_target(top),
        }

    def diff(self, name: str) -> tuple[int, dict]:
        try:
            task = load(self.top(), name)
        except TaskError as exc:
            return 404, {"error": str(exc)}
        shown = diff(task)
        return 200, {"diff": shown[:400_000], "cut": len(shown) > 400_000}

    def api(self, path: str, body: str) -> tuple[int, dict]:
        try:
            options = json.loads(body or "{}")
        except ValueError:
            options = None
        if not isinstance(options, dict):
            return 400, {"error": "The request body must be a JSON object."}
        name = str(options.get("name") or "")
        try:
            top = self.top()
            if path == "/api/tasks/start":
                task = prepare(Path(self.workspace).expanduser(), str(options.get("text") or ""), name or None, [])
                reply = {"task": self.launch(task)["name"]}
                if _shell_mode([]) == "off":
                    reply["note"] = SHELL_OFF_NOTE
                return 202, reply
            if path == "/api/tasks/stop":
                return 200, {"status": status_of(self.stop(top, name))}
            if path == "/api/tasks/resume":
                return 202, {"status": resume(top, name, str(options.get("text") or ""), web=self)["status"]}
            if path == "/api/tasks/merge":
                message = merge(top, name)
                self._close_pages(top, name)
                return 200, {"message": message}
            if path == "/api/tasks/discard":
                discard(top, name)
                self._close_pages(top, name)
                return 200, {"ok": True}
        except TaskError as exc:
            return 409, {"error": str(exc)}
        return 404, {"error": "No such action."}

    def _close_pages(self, top: Path, name: str) -> None:
        """Its working copy is gone: a core still open on it (a page that followed the task)
        would only fail from now on."""
        worktree = str(project_dir(top) / name)
        for core in list(self.cores.cores.values()):
            if core.workspace == worktree or core.workspace.startswith(worktree + os.sep):
                self.cores._drop(core)

    # -- running

    def launch(self, task: dict) -> dict:
        task.update(
            status="queued", runner="web", runner_pid=os.getpid(), runner_token=command_line(os.getpid()) or "quark",
            stop_requested=False, error="", core=None,
        )
        save(task)
        top = Path(task["project"])
        threading.Thread(target=self._run, args=(top, task["name"]), daemon=True).start()
        return task

    def stop(self, top: Path, name: str) -> dict:
        task = update(top, name, stop_requested=True)
        core = self.cores.cores.get(task.get("core") or "")
        if core is not None:
            core.send(f"task-{name}", json.dumps({"id": "stop", "method": "cancel"}))
        if task.get("runner") != "web" or not _alive(task):
            return stop_task(top, name, wait=0)
        return task

    def _run(self, top: Path, name: str) -> None:
        from .momentum import MODE
        from .schedule import Runner

        client = f"task-{name}"
        core = None
        finished = threading.Event()
        try:
            while not _slot_free(top, name):
                if load(top, name).get("stop_requested"):
                    update(top, name, status="stopped", ended=time.time())
                    return
                time.sleep(POLL_SECONDS)
            task = load(top, name)
            runner = Runner(self.cores, None, timeout=WEB_TIMEOUT)
            core = self.cores.start(client, task["workspace"])
            reply = runner._ask(core, client, "open_session", {"name": task["session"]})
            if "error" in reply:
                raise TaskError(str((reply["error"] or {}).get("message") or reply["error"]))
            runner._ask(core, client, "set_mode", {"mode": MODE})  # a page that follows it shows Momentum
            update(top, name, core=core.id, runs=task.get("runs", 0) + 1)
            core.pending_labels.append((task["message"].strip(), f"background task {name}"))
            after = core.seq
            reply = runner._ask(core, client, "send", {"text": task["message"], "mode": MODE})
            if "error" in reply:
                raise TaskError(str((reply["error"] or {}).get("message") or reply["error"]))
            turn = (reply.get("result") or {}).get("turn")
            threading.Thread(target=self._watch_stop, args=(top, name, core, client, finished), daemon=True).start()
            end = runner._wait(core, client, after, lambda e, d: e == "turn_end" and d.get("turn") == turn)
            if end is None:
                finish(top, name, summary="", ok=False, error="still running after the time limit for tasks")
            elif end.get("exit") is not None:
                finish(top, name, summary="", ok=False, error="Quark's core stopped")
            elif end.get("cancelled"):
                finish(top, name, summary=str(end.get("text") or ""), ok=False, stopped=True)
            elif end.get("error"):
                finish(top, name, summary=str(end.get("text") or ""), ok=False, error=str(end["error"]))
            else:
                text = str(end.get("text") or "")
                unfinished = unfinished_reason(text)
                finish(top, name, summary=text, ok=not unfinished, error=unfinished)
        except Exception as exc:  # noqa: BLE001 - recorded on the task, which the page shows
            try:
                finish(top, name, summary="", ok=False, error=str(exc) or exc.__class__.__name__)
            except Exception:  # noqa: BLE001 - its record is gone (discarded meanwhile)
                pass
        finally:
            finished.set()
            if core is not None:
                self.cores.detach(client)

    @staticmethod
    def _watch_stop(top: Path, name: str, core, client: str, finished: threading.Event) -> None:
        """A stop asked from elsewhere (`quark task stop` in a terminal) cancels the turn."""
        while not finished.wait(POLL_SECONDS):
            try:
                asked = load(top, name).get("stop_requested")
            except TaskError:
                asked = True
            if asked:
                core.send(client, json.dumps({"id": "stop", "method": "cancel"}))
                return
