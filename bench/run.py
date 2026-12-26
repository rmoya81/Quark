#!/usr/bin/env python3
"""Run the Quark vs pi vs OpenCode vs Codex vs Claude Code benchmark.

Each run copies a task's seed workspace into a fresh temporary git repository, gives
the agent the task's prompt once (non-interactive, every tool auto-approved), then
grades the result with hidden tests the agent never sees. The same model must be
used for every agent you compare; only the harness should change.

    python bench/run.py --self-check
    python bench/run.py --reps 3 --home bench-home/ \\
        --quark-args "--provider ollama --model qwen3-coder:30b" \\
        --pi-args "--provider ollama --model qwen3-coder:30b" \\
        --opencode-args "--model ollama/qwen3-coder:30b"

Agents: quark (Build mode, the default), quark-momentum (the same Quark in Momentum mode),
pi, opencode, codex and claude-code. `bench/e2e_fake.py` runs the whole harness against a
scripted fake model. With `--proxy-log`, requests and tokens are also read from the log of
`bench/record_proxy.py`, the same way for every agent.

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
import signal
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
    momentum: dict | None = None  # quark-momentum: criteria, met, check result, from the goal file
    started_at: float = 0.0  # wall clock, to match the proxy log
    ended_at: float = 0.0
    proxy: dict | None = None  # measured at bench/record_proxy.py: requests, input, cached, output, cut off


AGENTS = ("quark", "quark-momentum", "pi", "opencode", "codex", "claude-code", "quark-next", "quark-momentum-next")
# quark-next and quark-momentum-next: a second Quark build (--quark-next-cmd), say an unreleased
# fix next to the published version, run with the same --quark-args. Only with that option.
NEXT_AGENTS = ("quark-next", "quark-momentum-next")

# Settings the agents could pick up from the shell that starts the benchmark (another agent's
# session, API keys for other providers): dropped, so each agent sees only its home's settings.
# Pass one through with --keep-env NAME.
DROPPED_ENV_PREFIXES = ("CLAUDE", "ANTHROPIC_", "CODEX_", "OPENAI_", "OPENCODE", "PI_", "GEMINI_", "GOOGLE_API", "CCR_", "QUARK_")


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


def prepare_home(template: Path | None, parent: Path) -> Path | None:
    """A fresh copy of the template home for one run, so no run sees another's settings or history."""
    if template is None:
        return None
    home = parent / "home"
    shutil.copytree(template, home, symlinks=True)
    return home


def agent_env(home: Path | None, keep: list[str] | None = None) -> dict[str, str]:
    keep = set(keep or [])
    env = {k: v for k, v in os.environ.items() if k in keep or not k.upper().startswith(DROPPED_ENV_PREFIXES)}
    if home is not None:
        env.update(
            HOME=str(home),
            USERPROFILE=str(home),
            XDG_CONFIG_HOME=str(home / ".config"),
            XDG_DATA_HOME=str(home / ".local" / "share"),
            XDG_STATE_HOME=str(home / ".local" / "state"),
            XDG_CACHE_HOME=str(home / ".cache"),
        )
    return env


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


def quark_session_file(workspace: Path, home: Path | None = None) -> Path:
    """Same layout as quark.session.workspace_dir()."""
    resolved = workspace.expanduser().resolve()
    slug = re.sub(r"[^A-Za-z0-9._-]", "_", resolved.name)[:40] or "root"
    digest = hashlib.sha256(str(resolved).encode()).hexdigest()[:10]
    return (home or Path.home()) / ".quark" / "sessions" / f"{slug}-{digest}" / f"{SESSION_NAME}.json"


def quark_command(args: argparse.Namespace, workspace: Path, prompt: str, momentum: bool = False, next_build: bool = False) -> list[str]:
    return [
        *shlex.split(args.quark_next_cmd if next_build else args.quark_cmd),
        *shlex.split(args.quark_args),
        *(["--momentum", *shlex.split(args.momentum_args)] if momentum else []),
        "--workspace", str(workspace),
        "--session", SESSION_NAME,
        "--shell-mode", "auto",
        "--subagents-mode", "auto",
        "--skills-mode", "auto",
        "--no-stream",
        "chat", prompt,
    ]


def quark_metrics(workspace: Path, result: RunResult, transcript: Path, home: Path | None = None) -> None:
    path = quark_session_file(workspace, home)
    goal_file = path.parent / f".{SESSION_NAME}.goal.json"
    if goal_file.is_file():
        try:
            goal = json.loads(goal_file.read_text(encoding="utf-8"))
            # "requirements"/"proof" since Momentum proves the request's own sentences;
            # "criteria"/"done" in goals written by earlier versions (published runs).
            result.momentum = {
                "criteria": len(goal.get("requirements") or goal.get("criteria") or []),
                "met": len(goal.get("proof") or goal.get("done") or []),
                "doubts": len(goal.get("doubts") or []),  # proofs that name none of their requirement's terms
                "check": goal.get("check") or "",
                "check_result": goal.get("check_result") or "",
                "blocked": goal.get("blocked") or "",
            }
            shutil.copyfile(goal_file, transcript.with_name(transcript.name.replace(".session.json", ".goal.json")))
        except (OSError, ValueError):
            pass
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
        total_in = sum(int(u.get("input", 0)) for u in usage.values())
        cached = sum(int(u.get("cache_read", 0)) for u in usage.values())
        result.output_tokens = sum(int(u.get("output", 0)) for u in usage.values())
        # Quark's "input" is everything sent; split out the cache hits (Quark 0.12.0+ records
        # them) so the columns mean the same as pi's and OpenCode's.
        result.input_tokens = total_in - cached
        result.cache_read_tokens = cached if any("cache_read" in u for u in usage.values()) or cached else None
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


# --- OpenCode ------------------------------------------------------------------------


def opencode_command(args: argparse.Namespace, workspace: Path, prompt: str) -> list[str]:
    # --standalone: a private server for this run, not the shared background service, so the
    # run starts in the workspace and leaves nothing running. --auto approves every permission
    # that isn't explicitly denied, like the other agents' unattended modes.
    return [*shlex.split(args.opencode_cmd), "run", *shlex.split(args.opencode_args), "--standalone", "--auto", "--format", "json", prompt]


def opencode_metrics(stdout: str, result: RunResult) -> None:
    """From `opencode run --format json`: one step_finish per model request, one tool_use per call."""
    requests = 0
    tools: dict[str, int] = {}
    totals = {"input": 0, "output": 0, "cache_read": 0}
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        part = event.get("part") or {}
        if event.get("type") == "step_finish":
            requests += 1
            tokens = part.get("tokens") or {}
            totals["input"] += int(tokens.get("input") or 0)
            # Reasoning is output the model generated; Quark and pi count it in their output too.
            totals["output"] += int(tokens.get("output") or 0) + int(tokens.get("reasoning") or 0)
            totals["cache_read"] += int((tokens.get("cache") or {}).get("read") or 0)
        elif event.get("type") == "tool_use":
            name = part.get("tool", "?")
            tools[name] = tools.get(name, 0) + 1
    result.requests = requests
    result.tools = tools
    result.tool_calls = sum(tools.values())
    result.input_tokens = totals["input"]
    result.output_tokens = totals["output"]
    result.cache_read_tokens = totals["cache_read"]


# --- Codex --------------------------------------------------------------------------


def codex_command(args: argparse.Namespace, workspace: Path, prompt: str) -> list[str]:
    # Model and provider come from $HOME/.codex/config.toml in the run's home. No sandbox and no
    # approvals, like the other agents' unattended modes; the workspace is a throwaway copy.
    return [
        *shlex.split(args.codex_cmd), "exec", *shlex.split(args.codex_args),
        "--json", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox",
        "--cd", str(workspace), prompt,
    ]


def codex_metrics(stdout: str, result: RunResult) -> None:
    """From `codex exec --json`: usage per turn, one item per command or file change.

    Codex doesn't report how many model requests a turn took: that comes from the proxy log."""
    tools: dict[str, int] = {}
    totals = {"input": 0, "cached": 0, "output": 0}
    seen = False
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "item.completed":
            kind = (event.get("item") or {}).get("type", "?")
            if kind not in ("agent_message", "reasoning", "error", "todo_list"):
                tools[kind] = tools.get(kind, 0) + 1
        elif event.get("type") == "turn.completed":
            usage = event.get("usage") or {}
            seen = True
            totals["input"] += int(usage.get("input_tokens") or 0)
            totals["cached"] += int(usage.get("cached_input_tokens") or 0)
            totals["output"] += int(usage.get("output_tokens") or 0)
    result.tools = tools
    result.tool_calls = sum(tools.values())
    if seen:
        # Codex's input_tokens include the cached ones.
        result.input_tokens = totals["input"] - totals["cached"]
        result.cache_read_tokens = totals["cached"]
        result.output_tokens = totals["output"]


# --- Claude Code ----------------------------------------------------------------------


def claude_command(args: argparse.Namespace, workspace: Path, prompt: str) -> list[str]:
    # Endpoint and model come from $HOME/.claude/settings.json ("env") in the run's home.
    return [
        *shlex.split(args.claude_cmd), "-p", prompt, *shlex.split(args.claude_args),
        "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions",
    ]


def claude_metrics(stdout: str, result: RunResult) -> None:
    """From `claude -p --output-format stream-json`: assistant messages and the final result."""
    tools: dict[str, int] = {}
    requests: set[str] = set()
    final = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "assistant" and not event.get("parent_tool_use_id"):
            message = event.get("message") or {}
            if message.get("id") and message.get("model") != "<synthetic>":
                requests.add(message["id"])
            for block in message.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    tools[block.get("name", "?")] = tools.get(block.get("name", "?"), 0) + 1
        elif event.get("type") == "result":
            final = event
    result.requests = len(requests)
    result.tools = tools
    result.tool_calls = sum(tools.values())
    usage = (final or {}).get("usage") or {}
    if usage:
        # Anthropic's input_tokens exclude cache reads; cache writes are new input too.
        result.input_tokens = int(usage.get("input_tokens") or 0) + int(usage.get("cache_creation_input_tokens") or 0)
        result.cache_read_tokens = int(usage.get("cache_read_input_tokens") or 0)
        result.output_tokens = int(usage.get("output_tokens") or 0)


# --- proxy log -------------------------------------------------------------------------


def proxy_metrics(log: Path, started: float, ended: float) -> dict | None:
    """Requests and tokens the proxy saw while this run was going (runs are sequential).

    Counts every request, subagents' and side requests (titles, summaries) included."""
    if not log.is_file():
        return None
    totals = {"requests": 0, "input": 0, "cached": 0, "output": 0, "cut_off": 0, "errors": 0, "limited": 0}
    with open(log, encoding="utf-8") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not started <= float(entry.get("time") or 0) <= ended:
                continue
            totals["requests"] += 1
            if int(entry.get("status") or 0) >= 400 or entry.get("error"):
                totals["errors"] += 1
            if int(entry.get("status") or 0) == 429:
                totals["limited"] += 1  # the plan's usage limit (or a rate limit) was hit
            totals["input"] += int(entry.get("input") or 0)
            totals["cached"] += int(entry.get("cached") or 0)
            totals["output"] += int(entry.get("output") or 0)
            totals["cut_off"] += entry.get("stop") == "length"
    return totals


# --- runner ------------------------------------------------------------------------


def run_one(args: argparse.Namespace, agent: str, task: str, rep: int, out_dir: Path) -> RunResult:
    prompt = (TASKS_DIR / task / "prompt.md").read_text(encoding="utf-8").strip()
    parent = Path(tempfile.mkdtemp(prefix=f"bench-{agent}-{task}-"))
    workspace = prepare_workspace(task, parent)
    home = prepare_home(Path(args.home) if args.home else None, parent)
    if agent == "quark":
        command = quark_command(args, workspace, prompt)
    elif agent == "quark-momentum":
        command = quark_command(args, workspace, prompt, momentum=True)
    elif agent in NEXT_AGENTS:
        command = quark_command(args, workspace, prompt, momentum=agent == "quark-momentum-next", next_build=True)
    elif agent == "pi":
        command = pi_command(args, workspace, prompt)
    elif agent == "codex":
        command = codex_command(args, workspace, prompt)
    elif agent == "claude-code":
        command = claude_command(args, workspace, prompt)
    else:
        command = opencode_command(args, workspace, prompt)

    started_at = time.time()
    started = time.monotonic()
    exit_code, stdout, stderr, timed_out = run_process(command, workspace, agent_env(home, args.keep_env), args.timeout)
    seconds = round(time.monotonic() - started, 1)
    time.sleep(0.5)  # let the proxy write its last line
    ended_at = time.time()

    log = out_dir / "logs" / f"{agent}-{task}-{rep}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    shown = [("<prompt>" if part == prompt else part) for part in command]
    log.write_text(f"$ {shlex.join(shown)}\n\n--- stdout\n{stdout}\n--- stderr\n{stderr}\n", encoding="utf-8")

    result = RunResult(agent, task, rep, exit_code, timed_out, seconds, log=str(log.relative_to(out_dir)))
    result.started_at, result.ended_at = round(started_at, 3), round(ended_at, 3)
    if agent.startswith("quark"):
        quark_metrics(workspace, result, log.with_suffix(".session.json"), home)
    elif agent == "pi":
        pi_metrics(stdout, result)
    elif agent == "codex":
        codex_metrics(stdout, result)
    elif agent == "claude-code":
        claude_metrics(stdout, result)
    else:
        opencode_metrics(stdout, result)
    if args.proxy_log:
        result.proxy = proxy_metrics(Path(args.proxy_log), started_at, ended_at)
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


def run_process(command: list[str], cwd: Path, env: dict, timeout: int) -> tuple[int | None, str, str, bool]:
    """Run an agent; on timeout stop it and everything it started (OpenCode's server, shells)."""
    proc = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,  # pi waits for stdin when it isn't a terminal
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=os.name != "nt",
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return proc.returncode, stdout, stderr, False
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        proc.kill()
        stdout, stderr = proc.communicate()
        return None, stdout or "", stderr or "", True


def spent(results: list[RunResult], prices: list[float] | None) -> float:
    """Rough dollars spent so far (main agents only)."""
    if not prices:
        return 0.0
    price_in, price_out = prices[0], prices[1]
    price_cache = prices[2] if len(prices) > 2 else price_in
    total = 0.0
    for r in results:
        if r.proxy:
            fresh = r.proxy["input"] - r.proxy["cached"]
            total += fresh * price_in + r.proxy["output"] * price_out + r.proxy["cached"] * price_cache
        else:
            total += (r.input_tokens or 0) * price_in + (r.output_tokens or 0) * price_out + (r.cache_read_tokens or 0) * price_cache
    return total / 1e6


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
        *([f"- Each run's home: a fresh copy of `{meta['home']}`"] if meta.get("home") else []),
        "",
        "Means per agent and task. *Solved* = every hidden test and every test in the workspace passes.",
        "*Requests* = model round-trips of the main agent (subagent work is not included for any agent).",
        "*Input tok* excludes the tokens the server served from its prompt cache (next column); '–' = not reported.",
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
    agents = sorted({r.agent for r in results})
    lines += ["", "| Agent | Solved overall | Timeouts |", "|---|---|---|"]
    for agent in agents:
        rs = [r for r in results if r.agent == agent]
        lines.append(f"| {agent} | {sum(r.solved for r in rs)}/{len(rs)} | {sum(r.timed_out for r in rs)} |")
    measured = [r for r in results if r.proxy]
    if measured:
        lines += [
            "",
            "Measured at the proxy, the same way for every agent: all requests of the run, subagents' and",
            "side requests included. *Fresh in* = prompt tokens not served from the cache; *Cut off* =",
            "replies that hit the output limit; *Errors* = requests the server refused or failed.",
            "",
            "| Task | Agent | Requests | Fresh in | Cached in | Output | Cut off | Errors |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for task in sorted({r.task for r in measured}):
            for agent in sorted({r.agent for r in measured}):
                rs = [r for r in measured if r.task == task and r.agent == agent]
                if not rs:
                    continue
                lines.append(
                    f"| {task} | {agent} | {_mean([r.proxy['requests'] for r in rs])} | "
                    f"{_mean([r.proxy['input'] - r.proxy['cached'] for r in rs])} | {_mean([r.proxy['cached'] for r in rs])} | "
                    f"{_mean([r.proxy['output'] for r in rs])} | {sum(r.proxy['cut_off'] for r in rs)} | {sum(r.proxy['errors'] for r in rs)} |"
                )
        lines += ["", "| Agent | Runs | Requests | Fresh in | Cached in | Output | Cut off | Errors |", "|---|---|---|---|---|---|---|---|"]
        for agent in sorted({r.agent for r in measured}):
            rs = [r for r in measured if r.agent == agent]
            total = {k: sum(r.proxy[k] for r in rs) for k in ("requests", "input", "cached", "output", "cut_off", "errors")}
            lines.append(
                f"| {agent} | {len(rs)} | {total['requests']:,} | {total['input'] - total['cached']:,} | {total['cached']:,} | "
                f"{total['output']:,} | {total['cut_off']} | {total['errors']} |"
            )
    momentum = [r for r in results if r.momentum]
    if momentum:
        lines += [
            "",
            "Momentum runs: the request's requirements with proof Quark accepted (criteria the model marked met, in earlier versions), and Quark's own run of the check.",
            "",
            "| Task | Runs with a goal | Proven (met) | Check passed |",
            "|---|---|---|---|",
        ]
        for task in sorted({r.task for r in momentum}):
            rs = [r for r in momentum if r.task == task]
            met = sum(r.momentum["met"] for r in rs)
            total = sum(r.momentum["criteria"] for r in rs)
            passed = sum(r.momentum["check_result"] == "passed" for r in rs)
            lines.append(f"| {task} | {len(rs)} | {met}/{total} | {passed}/{len(rs)} |")
    lines += ["", "Per-run data: `results.jsonl`; agent output: `logs/` (Quark's full conversation in `logs/*.session.json`); final changes: `diffs/`."]
    return "\n".join(lines) + "\n"


def self_check(tasks: list[str]) -> int:
    """Every seed must pass its own tests and fail its hidden ones, so a solved run means a real
    fix; and the task's reference solution (`solution/`, copied over the seed) must solve it, so
    the task is possible and its hidden tests aren't wrong."""
    ok = True
    for task in tasks:
        parent = Path(tempfile.mkdtemp(prefix=f"bench-check-{task}-"))
        try:
            workspace = prepare_workspace(task, parent)
            result = RunResult("seed", task, 0, 0, False, 0.0)
            grade(task, workspace, result)
            good = result.own_tests_failed == 0 and result.own_tests_passed > 0 and result.hidden_failed > 0
            line = (
                f"seed tests {result.own_tests_passed} passed / {result.own_tests_failed} failed; "
                f"hidden {result.hidden_passed} passed / {result.hidden_failed} failed"
            )
            solution = TASKS_DIR / task / "solution"
            if solution.is_dir():
                shutil.copytree(solution, workspace, dirs_exist_ok=True)
                solved = RunResult("solution", task, 0, 0, False, 0.0)
                grade(task, workspace, solved)
                good &= solved.solved
                line += f"; reference solution: {'solves it' if solved.solved else 'DOES NOT SOLVE IT'} ({solved.hidden_passed} hidden passed)"
            else:
                line += "; no reference solution"
            ok &= good
            print(f"{'ok  ' if good else 'FAIL'} {task}: {line}")
        finally:
            shutil.rmtree(parent, ignore_errors=True)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent", action="append", choices=list(AGENTS), help="Agent to run (repeatable). Default: all six.")
    parser.add_argument("--task", action="append", choices=list_tasks(), help="Task to run (repeatable). Default: all.")
    parser.add_argument("--reps", type=int, default=3, help="Repetitions per agent and task (default 3).")
    parser.add_argument("--quark-cmd", default="quark", help="Command that starts Quark (default: quark).")
    parser.add_argument("--quark-args", default="", help="Extra Quark arguments, e.g. \"--provider ollama --model X\".")
    parser.add_argument("--quark-next-cmd", default=None, help="A second Quark build for quark-next and quark-momentum-next (same --quark-args).")
    parser.add_argument("--pi-cmd", default="pi", help="Command that starts pi (default: pi).")
    parser.add_argument("--pi-args", default="", help="Extra pi arguments, e.g. \"--provider ollama --model X\".")
    parser.add_argument("--opencode-cmd", default="opencode", help="Command that starts OpenCode (default: opencode).")
    parser.add_argument("--opencode-args", default="", help="Extra `opencode run` arguments, e.g. \"--model ollama/X\".")
    parser.add_argument("--codex-cmd", default="codex", help="Command that starts Codex (default: codex).")
    parser.add_argument("--codex-args", default="", help="Extra `codex exec` arguments (model and provider go in the home's .codex/config.toml).")
    parser.add_argument("--claude-cmd", default="claude", help="Command that starts Claude Code (default: claude).")
    parser.add_argument("--claude-args", default="", help="Extra `claude -p` arguments (endpoint and model go in the home's .claude/settings.json).")
    parser.add_argument("--keep-env", action="append", default=[], metavar="NAME", help="Pass this environment variable to the agents even if it looks like another agent's setting (repeatable).")
    parser.add_argument("--proxy-log", default=None, help="Log of bench/record_proxy.py: also count each run's requests and tokens there.")
    parser.add_argument(
        "--stop-at-requests",
        type=int,
        default=None,
        help="With --proxy-log: start no new run once the runs so far made this many requests (for plans that count requests).",
    )
    parser.add_argument("--resume", action="store_true", help="Keep the runs already in --out/results.jsonl and do only the missing ones.")
    parser.add_argument(
        "--momentum-args",
        default="",
        help="Extra arguments for quark-momentum on top of --quark-args, e.g. \"--momentum-minutes 30\".",
    )
    parser.add_argument(
        "--price",
        default=None,
        help="Dollars per million tokens, \"input,output[,cache-read]\" (e.g. \"0.15,0.50,0.03\"): prints the "
        "running cost. Rough: subagent tokens aren't counted, and Quark's input has no cache split.",
    )
    parser.add_argument(
        "--stop-at-cost",
        type=float,
        default=None,
        help="With --price: start no new run once the runs so far cost about this many dollars.",
    )
    parser.add_argument(
        "--home",
        default=None,
        help="Template home directory: each run gets a fresh copy as HOME (and XDG dirs), so only the "
        "settings in it apply and no run sees another's history. See bench/README.md.",
    )
    parser.add_argument("--timeout", type=int, default=1800, help="Seconds before a run is stopped (default 1800).")
    parser.add_argument("--out", default=None, help="Results directory (default: bench/results/<timestamp>).")
    parser.add_argument("--keep-workspaces", action="store_true", help="Keep each run's workspace for inspection.")
    parser.add_argument("--self-check", action="store_true", help="Only check the task fixtures; no agent runs.")
    args = parser.parse_args(argv)

    tasks = args.task or list_tasks()
    if args.self_check:
        return self_check(tasks)

    agents = args.agent or [a for a in AGENTS if a not in NEXT_AGENTS or args.quark_next_cmd]
    if any(a in NEXT_AGENTS for a in agents) and not args.quark_next_cmd:
        parser.error("quark-next and quark-momentum-next need --quark-next-cmd")
    commands = {
        "quark": args.quark_cmd,
        "quark-momentum": args.quark_cmd,
        "pi": args.pi_cmd,
        "opencode": args.opencode_cmd,
        "codex": args.codex_cmd,
        "claude-code": args.claude_cmd,
        "quark-next": args.quark_next_cmd or "",
        "quark-momentum-next": args.quark_next_cmd or "",
    }
    prices = [float(x) for x in args.price.split(",")] if args.price else None
    if prices is not None and len(prices) not in (2, 3):
        parser.error("--price takes \"input,output\" or \"input,output,cache-read\" dollars per million tokens")
    if args.stop_at_cost is not None and prices is None:
        parser.error("--stop-at-cost needs --price")
    if args.home and not Path(args.home).is_dir():
        parser.error(f"--home {args.home!r} is not a directory")
    for agent in agents:
        if not shutil.which(shlex.split(commands[agent])[0]):
            flag = {"claude-code": "claude", "quark-momentum": "quark", "quark-next": "quark-next", "quark-momentum-next": "quark-next"}.get(agent, agent)
            parser.error(f"{agent}: command {commands[agent]!r} not found on PATH (see --{flag}-cmd)")

    now = datetime.now(timezone.utc)
    out_dir = Path(args.out) if args.out else BENCH_DIR / "results" / now.strftime("%Y%m%dT%H%M%SZ")
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "date": now.strftime("%Y-%m-%d %H:%M"),
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": platform.python_version(),
        "reps": args.reps,
        "versions": {agent: tool_version(commands[agent]) for agent in agents},
        "args": {
            "quark": args.quark_args,
            "quark-momentum": f"{args.quark_args} --momentum {args.momentum_args}".strip(),
            "pi": args.pi_args,
            "opencode": args.opencode_args,
            "codex": args.codex_args,
            "claude-code": args.claude_args,
            "quark-next": args.quark_args,
            "quark-momentum-next": f"{args.quark_args} --momentum {args.momentum_args}".strip(),
        },
        "proxy_log": args.proxy_log,
        "home": str(Path(args.home).resolve()) if args.home else None,
    }
    meta["args"] = {agent: meta["args"][agent] for agent in agents}
    results: list[RunResult] = []
    done: set[tuple[str, str, int]] = set()
    previous = out_dir / "results.jsonl"
    if args.resume and previous.is_file():
        for line in previous.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = RunResult(**json.loads(line))
                results.append(r)
                done.add((r.agent, r.task, r.rep))
        print(f"Resuming: {len(done)} runs already done.", flush=True)
    elif previous.is_file() and previous.stat().st_size:
        parser.error(f"{previous} already has runs: use --resume to continue it, or another --out")
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    stopped = None
    with open(out_dir / "results.jsonl", "a", encoding="utf-8") as jsonl:
        # Interleave agents within each repetition so drift (server load, rate limits)
        # affects all agents alike.
        for rep in range(1, args.reps + 1):
            for task in tasks:
                for agent in agents:
                    if (agent, task, rep) in done:
                        continue
                    requests_so_far = sum((r.proxy or {}).get("requests", 0) for r in results)
                    if args.stop_at_requests is not None and requests_so_far >= args.stop_at_requests:
                        stopped = f"Stopped before {agent} {task} (rep {rep}): {requests_so_far} requests made, limit {args.stop_at_requests}."
                        break
                    if args.stop_at_cost is not None and spent(results, prices) >= args.stop_at_cost:
                        stopped = f"Stopped before {agent} {task} (rep {rep}): about ${spent(results, prices):.2f} spent, limit ${args.stop_at_cost:.2f}."
                        break
                    print(f"[{rep}/{args.reps}] {agent:14} {task} ...", flush=True)
                    result = run_one(args, agent, task, rep, out_dir)
                    if result.proxy and result.proxy.get("limited"):
                        # The server refused requests for the usage limit: this run doesn't count.
                        # Stop cleanly; --resume after the limit resets runs it again.
                        stopped = (
                            f"Stopped at {agent} {task} (rep {rep}): the server answered 429 (usage or rate limit) "
                            f"{result.proxy['limited']} time(s). That run is not kept; rerun with --resume once the limit resets."
                        )
                        break
                    results.append(result)
                    jsonl.write(json.dumps(asdict(result)) + "\n")
                    jsonl.flush()
                    print(
                        f"    solved={result.solved} hidden={result.hidden_passed}/{result.hidden_passed + result.hidden_failed} "
                        f"requests={result.requests} tools={result.tool_calls} {result.seconds}s"
                        + (f" proxy={result.proxy['requests']}req/{result.proxy['cut_off']}cut/{result.proxy['errors']}err" if result.proxy else "")
                        + (f" {sum((r.proxy or {}).get('requests', 0) for r in results)} requests so far" if result.proxy else "")
                        + (" TIMEOUT" if result.timed_out else "")
                        + (f" ~${spent(results, prices):.2f} so far" if prices else ""),
                        flush=True,
                    )
                if stopped:
                    break
            if stopped:
                break

    summary = summarize(results, meta)
    if stopped:
        summary += f"\n**{stopped}**\n"
        print(stopped)
    (out_dir / "SUMMARY.md").write_text(summary, encoding="utf-8")
    print("\n" + summary)
    print(f"Saved to {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
