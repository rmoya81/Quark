#!/usr/bin/env python3
"""Check the whole benchmark harness end to end, with no real model.

Starts `fake_model.py` (a scripted model server that applies each task's reference solution
through the agent's own shell tool) behind `record_proxy.py`, as in a real run, writes a home
directory that points every agent at the proxy, runs `run.py` once per agent and task, and
fails unless every run was solved and every run's metrics were read, by the agent and at the
proxy. Run it after changing the harness, a task, or an agent's version:

    python bench/e2e_fake.py                                # every agent and task
    python bench/e2e_fake.py --agent opencode --task shop   # a quick one

The agents must be installed (`--quark-cmd`, `--pi-cmd`, `--opencode-cmd`, `--codex-cmd`,
`--claude-cmd` as in run.py).
It also leaves `requests.jsonl` (every request the agents sent) in the results directory;
`bench/estimate.py` reads it to say how large each agent's requests are.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH_DIR))

import make_home  # noqa: E402
import run  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_home(home: Path, base_url: str) -> None:
    """The same endpoint for every agent, each with its own model name so the log tells them apart."""
    make_home.write_home(
        home,
        base_url,
        {"pi": "fake-pi", "opencode": "fake-opencode", "codex": "fake-codex", "claude-code": "fake-claude-code"},
        context=32768,
        max_output=32000,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent", action="append", choices=list(run.AGENTS))
    parser.add_argument("--task", action="append", choices=run.list_tasks())
    parser.add_argument("--quark-cmd", default="quark")
    parser.add_argument("--quark-next-cmd", default=None, help="Also check quark-next and quark-momentum-next with this build.")
    parser.add_argument("--pi-cmd", default="pi")
    parser.add_argument("--opencode-cmd", default="opencode")
    parser.add_argument("--codex-cmd", default="codex")
    parser.add_argument("--claude-cmd", default="claude")
    parser.add_argument("--out", default=None, help="Results directory (default: a temporary one).")
    args = parser.parse_args()

    port, proxy_port = free_port(), free_port()
    base_url = f"http://127.0.0.1:{proxy_port}/v1"
    out = Path(args.out or tempfile.mkdtemp(prefix="bench-e2e-"))
    out.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="bench-e2e-home-")) / "home"
    home.mkdir()
    write_home(home, base_url)
    log = out / "requests.jsonl"
    proxy_log = out / "proxy.jsonl"
    server = subprocess.Popen(
        [sys.executable, str(BENCH_DIR / "fake_model.py"), "--port", str(port), "--log", str(log)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    proxy = subprocess.Popen(
        [sys.executable, str(BENCH_DIR / "record_proxy.py"), "--upstream", f"http://127.0.0.1:{port}/v1",
         "--port", str(proxy_port), "--log", str(proxy_log), "--max-output", "32000"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        os.environ.setdefault("IS_SANDBOX", "1")  # Claude Code refuses to skip permissions as root otherwise
    try:
        server.stdout.readline()  # "fake model on ..." once it listens
        proxy.stdout.readline()
        time.sleep(0.2)
        argv = [
            "--reps", "1",
            "--timeout", "300",
            "--home", str(home),
            "--out", str(out),
            "--proxy-log", str(proxy_log),
            "--quark-cmd", args.quark_cmd,
            "--quark-args", f"--provider custom --base-url {base_url} --model fake-quark --context-window 32768 --max-tokens 32000",
            "--momentum-args", "--momentum-minutes 5",
            "--pi-cmd", args.pi_cmd,
            "--pi-args", "--provider bench --model fake-pi",
            "--opencode-cmd", args.opencode_cmd,
            "--opencode-args", "--model bench/fake-opencode",
            "--codex-cmd", args.codex_cmd,
            "--claude-cmd", args.claude_cmd,
        ]
        if args.quark_next_cmd:
            argv += ["--quark-next-cmd", args.quark_next_cmd]
        for agent in args.agent or []:
            argv += ["--agent", agent]
        for task in args.task or []:
            argv += ["--task", task]
        code = run.main(argv)
    finally:
        for process in (proxy, server):
            process.terminate()
            process.wait(timeout=10)

    capped = [json.loads(line).get("max_tokens") for line in log.read_text(encoding="utf-8").splitlines() if '"api"' in line]
    results = [json.loads(line) for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    problems = []
    for r in results:
        name = f"{r['agent']} {r['task']}"
        if not r["solved"]:
            problems.append(f"{name}: not solved (hidden {r['hidden_passed']}/{r['hidden_passed'] + r['hidden_failed']}, see {r['log']})")
        # Codex doesn't say how many requests it made; the proxy does, for every agent.
        own_requests = r["requests"] if r["agent"] != "codex" else 1
        if not own_requests or not r["tool_calls"] or not r["input_tokens"] or not r["output_tokens"]:
            problems.append(f"{name}: metrics missing: requests={r['requests']} tools={r['tool_calls']} in={r['input_tokens']} out={r['output_tokens']}")
        seen = r.get("proxy") or {}
        if not seen.get("requests") or not seen.get("input") or not seen.get("output") or seen.get("errors"):
            problems.append(f"{name}: proxy metrics wrong: {seen}")
        if r["agent"] in ("quark-momentum", "quark-momentum-next") and not (r.get("momentum") or {}).get("criteria"):
            problems.append(f"{name}: no Momentum goal recorded")
    if any(c != 32000 for c in capped):
        problems.append(f"the proxy didn't give every request the same output limit: {sorted(set(map(str, capped)))}")
    print(f"\nEnd-to-end check: {len(results)} runs, {len(problems)} problems. Results and request log in {out}")
    for problem in problems:
        print("  - " + problem)
    return 1 if problems or code else 0


if __name__ == "__main__":
    raise SystemExit(main())
