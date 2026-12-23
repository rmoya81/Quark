#!/usr/bin/env python3
"""Check the whole benchmark harness end to end, with no real model.

Starts `fake_model.py` (a scripted OpenAI-compatible server that applies each task's reference
solution through the agent's own shell tool), writes a home directory that points every agent
at it, runs `run.py` once per agent and task, and fails unless every run was solved and every
run's metrics were read. Run it after changing the harness, a task, or an agent's version:

    python bench/e2e_fake.py                                # every agent and task
    python bench/e2e_fake.py --agent opencode --task shop   # a quick one

The agents must be installed (`--quark-cmd`, `--pi-cmd`, `--opencode-cmd` as in run.py).
It also leaves `requests.jsonl` (every request the agents sent) in the results directory;
`bench/estimate.py` reads it to say how large each agent's requests are.
"""

from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH_DIR))

import run  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_home(home: Path, base_url: str) -> None:
    """The same endpoint for every agent, each with its own model name so the log tells them apart."""
    (home / ".pi" / "agent").mkdir(parents=True)
    (home / ".pi" / "agent" / "models.json").write_text(
        json.dumps(
            {
                "providers": {
                    "bench": {
                        "baseUrl": base_url,
                        "api": "openai-completions",
                        "apiKey": "none",
                        "models": [{"id": "fake-pi", "contextWindow": 32768, "maxTokens": 16384}],
                    }
                }
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (home / ".config" / "opencode").mkdir(parents=True)
    (home / ".config" / "opencode" / "opencode.json").write_text(
        json.dumps(
            {
                "$schema": "https://opencode.ai/config.json",
                "providers": {
                    "bench": {
                        "name": "Bench",
                        "package": "@opencode/ai/providers/openai-compatible",
                        "settings": {"baseURL": base_url, "apiKey": "none"},
                        "models": {"fake-opencode": {"name": "fake", "limit": {"context": 32768, "output": 16384}}},
                    }
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent", action="append", choices=list(run.AGENTS))
    parser.add_argument("--task", action="append", choices=run.list_tasks())
    parser.add_argument("--quark-cmd", default="quark")
    parser.add_argument("--pi-cmd", default="pi")
    parser.add_argument("--opencode-cmd", default="opencode")
    parser.add_argument("--out", default=None, help="Results directory (default: a temporary one).")
    args = parser.parse_args()

    port = free_port()
    base_url = f"http://127.0.0.1:{port}/v1"
    out = Path(args.out or tempfile.mkdtemp(prefix="bench-e2e-"))
    out.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="bench-e2e-home-")) / "home"
    home.mkdir()
    write_home(home, base_url)
    log = out / "requests.jsonl"
    server = subprocess.Popen(
        [sys.executable, str(BENCH_DIR / "fake_model.py"), "--port", str(port), "--log", str(log)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        server.stdout.readline()  # "fake model on ..." once it listens
        time.sleep(0.2)
        argv = [
            "--reps", "1",
            "--timeout", "300",
            "--home", str(home),
            "--out", str(out),
            "--quark-cmd", args.quark_cmd,
            "--quark-args", f"--provider custom --base-url {base_url} --model fake-quark --context-window 32768 --max-tokens 16384",
            "--momentum-args", "--momentum-minutes 5",
            "--pi-cmd", args.pi_cmd,
            "--pi-args", "--provider bench --model fake-pi",
            "--opencode-cmd", args.opencode_cmd,
            "--opencode-args", "--model bench/fake-opencode",
        ]
        for agent in args.agent or []:
            argv += ["--agent", agent]
        for task in args.task or []:
            argv += ["--task", task]
        code = run.main(argv)
    finally:
        server.terminate()
        server.wait(timeout=10)

    results = [json.loads(line) for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    problems = []
    for r in results:
        name = f"{r['agent']} {r['task']}"
        if not r["solved"]:
            problems.append(f"{name}: not solved (hidden {r['hidden_passed']}/{r['hidden_passed'] + r['hidden_failed']}, see {r['log']})")
        if not r["requests"] or not r["tool_calls"] or not r["input_tokens"] or not r["output_tokens"]:
            problems.append(f"{name}: metrics missing: requests={r['requests']} tools={r['tool_calls']} in={r['input_tokens']} out={r['output_tokens']}")
        if r["agent"] == "quark-momentum" and not (r.get("momentum") or {}).get("criteria"):
            problems.append(f"{name}: no Momentum goal recorded")
    print(f"\nEnd-to-end check: {len(results)} runs, {len(problems)} problems. Results and request log in {out}")
    for problem in problems:
        print("  - " + problem)
    return 1 if problems or code else 0


if __name__ == "__main__":
    raise SystemExit(main())
