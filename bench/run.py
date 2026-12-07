#!/usr/bin/env python3
"""Run the Quark vs pi benchmark.

Each run copies a task's seed workspace into a fresh temporary git repository, gives
the agent the task's prompt once (non-interactive, every tool auto-approved), then
grades the result with hidden tests the agent never sees. The same model must be
used for every agent you compare; only the harness should change.

    python bench/run.py --self-check
    python bench/run.py --agent quark --agent pi --reps 3 \\
        --quark-args "--provider ollama --model qwen3-coder:30b" \\
        --pi-args "--provider ollama --model qwen3-coder:30b"

See bench/README.md for the setup and what each number means.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
TASKS_DIR = BENCH_DIR / "tasks"
SESSION_NAME = "bench"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "bench",
    "GIT_AUTHOR_EMAIL": "bench@localhost",
    "GIT_COMMITTER_NAME": "bench",
    "GIT_COMMITTER_EMAIL": "bench@localhost",
}


@dataclass
class RunResult:
    agent: str
    task: str
    rep: int
    exit_code: int | None
    timed_out: bool
    seconds: float
    requests: int | None = None
    tool_calls: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    hidden_passed: int = 0
    hidden_failed: int = 0
    own_tests_passed: int = 0
    own_tests_failed: int = 0
    solved: bool = False
    tools: dict[str, int] = field(default_factory=dict)
    log: str = ""


def list_tasks() -> list[str]:
    return sorted(p.name for p in TASKS_DIR.iterdir() if (p / "prompt.md").is_file())


def prepare_workspace(task: str, parent: Path) -> Path:
    workspace = parent / task
    shutil.copytree(TASKS_DIR / task / "workspace", workspace)
    env = {**os.environ, **GIT_ENV}
    for cmd in (
        ["git", "init", "-q"],
        ["git", "add", "-A"],
        ["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "seed"],
    ):
        subprocess.run(cmd, cwd=workspace, env=env, check=True)
    return workspace


_PYTEST_COUNTS = re.compile(r"(\d+) (passed|failed|error|errors)")


def run_pytest(workspace: Path, target: str) -> tuple[int, int]:
    """(passed, failed+errors) for `python -m pytest target` inside the workspace."""
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", target],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=300,
    )
    tail = proc.stdout.strip().splitlines()[-1:] or [""]
    passed = failed = 0
    for number, kind in _PYTEST_COUNTS.findall(tail[0]):
        if kind == "passed":
            passed = int(number)
        else:
            failed += int(number)
    if proc.returncode not in (0, 1) and failed == 0:
        failed = 1  # collection error, import error, crash...
    return passed, failed


def grade(task: str, workspace: Path, result: RunResult) -> None:
    hidden = workspace / ".bench_hidden"
    if hidden.exists():
        shutil.rmtree(hidden)
    shutil.copytree(TASKS_DIR / task / "hidden", hidden)
    result.hidden_passed, result.hidden_failed = run_pytest(workspace, ".bench_hidden")
    result.own_tests_passed, result.own_tests_failed = run_pytest(workspace, "tests")
    result.solved = result.hidden_failed == 0 and result.hidden_passed > 0 and result.own_tests_failed == 0


# --- Quark -------------------------------------------------------------------------


def quark_session_file(workspace: Path) -> Path:
    """Same layout as quark.session.workspace_dir()."""
    resolved = workspace.expanduser().resolve()
    slug = re.sub(r"[^A-Za-z0-9._-]", "_", resolved.name)[:40] or "root"
    digest = hashlib.sha256(str(resolved).encode()).hexdigest()[:10]
    return Path.home() / ".quark" / "sessions" / f"{slug}-{digest}" / f"{SESSION_NAME}.json"


def quark_command(args: argparse.Namespace, workspace: Path, prompt: str) -> list[str]:
    return [
        *shlex.split(args.quark_cmd),
        *shlex.split(args.quark_args),
        "--workspace", str(workspace),
        "--session", SESSION_NAME,
        "--shell-mode", "auto",
        "--subagents-mode", "auto",
        "--skills-mode", "auto",
        "--no-stream",
        "chat", prompt,
    ]


def quark_metrics(workspace: Path, result: RunResult, transcript: Path) -> None:
    path = quark_session_file(workspace)
    if not path.is_file():
        return
    # Keep the full conversation (every tool call and result) next to pi's JSONL log.
    shutil.copyfile(path, transcript)
    data = json.loads(path.read_text(encoding="utf-8"))
    assistant = [m for m in data.get("messages", []) if m.get("role") == "assistant"]
    result.requests = len(assistant)
    tools: dict[str, int] = {}
    for message in assistant:
        for call in message.get("tool_calls") or []:
            tools[call.get("name", "?")] = tools.get(call.get("name", "?"), 0) + 1
    result.tools = tools
    result.tool_calls = sum(tools.values())
    usage = data.get("usage") or {}
    if usage:
        result.input_tokens = sum(int(u.get("input", 0)) for u in usage.values())
        result.output_tokens = sum(int(u.get("output", 0)) for u in usage.values())
    result.cache_read_tokens = None  # Quark doesn't report cache reads separately.
    shutil.rmtree(path.parent, ignore_errors=True)


# --- pi ----------------------------------------------------------------------------


def pi_command(args: argparse.Namespace, workspace: Path, prompt: str) -> list[str]:
    return [*shlex.split(args.pi_cmd), *shlex.split(args.pi_args), "--mode", "json", "--no-session", prompt]


def pi_metrics(stdout: str, result: RunResult) -> None:
    requests = 0
    tools: dict[str, int] = {}
    totals = {"input": 0, "output": 0, "cacheRead": 0}
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind = event.get("type")
        if kind == "message_end" and (event.get("message") or {}).get("role") == "assistant":
            requests += 1
            usage = event["message"].get("usage") or {}
            for key in totals:
                totals[key] += int(usage.get(key) or 0)
        elif kind == "tool_execution_start":
            name = event.get("toolName", "?")
            tools[name] = tools.get(name, 0) + 1
    result.requests = requests
    result.tools = tools
    result.tool_calls = sum(tools.values())
    result.input_tokens = totals["input"]
    result.output_tokens = totals["output"]
    result.cache_read_tokens = totals["cacheRead"]


# --- runner ------------------------------------------------------------------------


def run_one(args: argparse.Namespace, agent: str, task: str, rep: int, out_dir: Path) -> RunResult:
    prompt = (TASKS_DIR / task / "prompt.md").read_text(encoding="utf-8").strip()
    parent = Path(tempfile.mkdtemp(prefix=f"bench-{agent}-{task}-"))
    workspace = prepare_workspace(task, parent)
    build = quark_command if agent == "quark" else pi_command
    command = build(args, workspace, prompt)

    started = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            command, cwd=workspace, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=args.timeout
        )
        exit_code, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        timed_out, exit_code = True, None
        stdout = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
    seconds = round(time.monotonic() - started, 1)

    log = out_dir / "logs" / f"{agent}-{task}-{rep}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(f"$ {shlex.join(command[:-1])} <prompt>\n\n--- stdout\n{stdout}\n--- stderr\n{stderr}\n", encoding="utf-8")

    result = RunResult(agent, task, rep, exit_code, timed_out, seconds, log=str(log.relative_to(out_dir)))
    if agent == "quark":
        quark_metrics(workspace, result, log.with_suffix(".session.json"))
    else:
        pi_metrics(stdout, result)
    grade(task, workspace, result)

    subprocess.run(["git", "add", "-A"], cwd=workspace)
    full = subprocess.run(["git", "diff", "--cached", "HEAD", "--", ".", ":!.bench_hidden"], cwd=workspace, capture_output=True, text=True).stdout
    (out_dir / "diffs").mkdir(exist_ok=True)
    (out_dir / "diffs" / f"{agent}-{task}-{rep}.diff").write_text(full, encoding="utf-8")
    if args.keep_workspaces:
        print(f"    workspace kept: {workspace}")
    else:
        shutil.rmtree(parent, ignore_errors=True)
    return result


def tool_version(command: str) -> str:
    try:
        proc = subprocess.run([*shlex.split(command), "--version"], capture_output=True, text=True, timeout=60)
        return (proc.stdout or proc.stderr).strip().splitlines()[0]
    except (OSError, subprocess.SubprocessError, IndexError):
        return "unknown"


def _mean(values: list) -> str:
    values = [v for v in values if v is not None]
    if not values:
        return "–"
    m = statistics.mean(values)
    return f"{m:,.1f}" if m < 1000 else f"{m:,.0f}"


def summarize(results: list[RunResult], meta: dict) -> str:
    lines = [
        "# Benchmark results",
        "",
        f"- Date (UTC): {meta['date']}",
        f"- Platform: {meta['platform']}, Python {meta['python']}",
        *(f"- {name}: `{version}` — args `{meta['args'][name]}`" for name, version in meta["versions"].items()),
        f"- Repetitions per agent and task: {meta['reps']}",
        "",
        "Means per agent and task. *Solved* = every hidden test and every test in the workspace passes.",
        "*Requests* = model round-trips of the main agent (subagent work is not included for either agent).",
        "",
        "| Task | Agent | Solved | Requests | Tool calls | Input tok | Cache-read tok | Output tok | Seconds |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for task in sorted({r.task for r in results}):
        for agent in sorted({r.agent for r in results}):
            rs = [r for r in results if r.task == task and r.agent == agent]
            if not rs:
                continue
            solved = sum(r.solved for r in rs)
            lines.append(
                f"| {task} | {agent} | {solved}/{len(rs)} | {_mean([r.requests for r in rs])} | "
                f"{_mean([r.tool_calls for r in rs])} | {_mean([r.input_tokens for r in rs])} | "
                f"{_mean([r.cache_read_tokens for r in rs])} | {_mean([r.output_tokens for r in rs])} | "
                f"{_mean([r.seconds for r in rs])} |"
            )
    lines += ["", "Per-run data: `results.jsonl`; agent output: `logs/` (Quark's full conversation in `logs/*.session.json`); final changes: `diffs/`."]
    return "\n".join(lines) + "\n"


def self_check(tasks: list[str]) -> int:
    """Every seed must pass its own tests and fail its hidden ones, so a solved run means a real fix."""
    ok = True
    for task in tasks:
        parent = Path(tempfile.mkdtemp(prefix=f"bench-check-{task}-"))
        try:
            workspace = prepare_workspace(task, parent)
            result = RunResult("seed", task, 0, 0, False, 0.0)
            grade(task, workspace, result)
            good = result.own_tests_failed == 0 and result.own_tests_passed > 0 and result.hidden_failed > 0
            ok &= good
            print(
                f"{'ok  ' if good else 'FAIL'} {task}: seed tests {result.own_tests_passed} passed / "
                f"{result.own_tests_failed} failed; hidden {result.hidden_passed} passed / {result.hidden_failed} failed"
            )
        finally:
            shutil.rmtree(parent, ignore_errors=True)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent", action="append", choices=["quark", "pi"], help="Agent to run (repeatable). Default: both.")
    parser.add_argument("--task", action="append", choices=list_tasks(), help="Task to run (repeatable). Default: all.")
    parser.add_argument("--reps", type=int, default=3, help="Repetitions per agent and task (default 3).")
    parser.add_argument("--quark-cmd", default="quark", help="Command that starts Quark (default: quark).")
    parser.add_argument("--quark-args", default="", help="Extra Quark arguments, e.g. \"--provider ollama --model X\".")
    parser.add_argument("--pi-cmd", default="pi", help="Command that starts pi (default: pi).")
    parser.add_argument("--pi-args", default="", help="Extra pi arguments, e.g. \"--provider ollama --model X\".")
    parser.add_argument("--timeout", type=int, default=1800, help="Seconds before a run is stopped (default 1800).")
    parser.add_argument("--out", default=None, help="Results directory (default: bench/results/<timestamp>).")
    parser.add_argument("--keep-workspaces", action="store_true", help="Keep each run's workspace for inspection.")
    parser.add_argument("--self-check", action="store_true", help="Only check the task fixtures; no agent runs.")
    args = parser.parse_args(argv)

    tasks = args.task or list_tasks()
    if args.self_check:
        return self_check(tasks)

    agents = args.agent or ["quark", "pi"]
    commands = {"quark": args.quark_cmd, "pi": args.pi_cmd}
    for agent in agents:
        if not shutil.which(shlex.split(commands[agent])[0]):
            parser.error(f"{agent}: command {commands[agent]!r} not found on PATH (see --{agent}-cmd)")

    now = datetime.now(timezone.utc)
    out_dir = Path(args.out) if args.out else BENCH_DIR / "results" / now.strftime("%Y%m%dT%H%M%SZ")
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "date": now.strftime("%Y-%m-%d %H:%M"),
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": platform.python_version(),
        "reps": args.reps,
        "versions": {agent: tool_version(commands[agent]) for agent in agents},
        "args": {"quark": args.quark_args, "pi": args.pi_args},
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    results: list[RunResult] = []
    with open(out_dir / "results.jsonl", "a", encoding="utf-8") as jsonl:
        # Interleave agents within each repetition so drift (server load, rate limits)
        # affects both agents alike.
        for rep in range(1, args.reps + 1):
            for task in tasks:
                for agent in agents:
                    print(f"[{rep}/{args.reps}] {agent:5} {task} ...", flush=True)
                    result = run_one(args, agent, task, rep, out_dir)
                    results.append(result)
                    jsonl.write(json.dumps(asdict(result)) + "\n")
                    jsonl.flush()
                    print(
                        f"    solved={result.solved} hidden={result.hidden_passed}/{result.hidden_passed + result.hidden_failed} "
                        f"requests={result.requests} tools={result.tool_calls} {result.seconds}s"
                        + (" TIMEOUT" if result.timed_out else ""),
                        flush=True,
                    )

    summary = summarize(results, meta)
    (out_dir / "SUMMARY.md").write_text(summary, encoding="utf-8")
    print("\n" + summary)
    print(f"Saved to {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
