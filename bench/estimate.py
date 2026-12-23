#!/usr/bin/env python3
"""Estimate how many tokens a full benchmark run will use, before spending any.

    python bench/estimate.py --requests /tmp/bench-e2e-XXXX/requests.jsonl --reps 3

It is a rough guide for a budget, not a measurement. It combines:

- what each agent sends with every request before any conversation (system prompt and tool
  definitions), read from the request log of `e2e_fake.py` (about 4 characters per token);
- per-task numbers measured with a real model (Qwen4-35B-A3B, December 2026, see README):
  requests per run, and the total context and output of a run;
- assumptions, stated below, for what wasn't measured: the four newer tasks are taken to cost
  like the two hard measured ones, OpenCode to need as many requests as pi, and Momentum 40%
  more requests than Build (nudges, Quark's own check).

The real numbers depend mostly on the model: a model that thinks at length or loops costs
several times more. Read the low/high columns as the likely range.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path

# Measured, 3 runs each (bench/README.md, Qwen4-35B-A3B): requests per run, total context sent per
# run (pi: input + cache read), output tokens per run. Subagent requests are not in these numbers.
MEASURED = {
    #               quark: req, context, output     pi: req, context, output
    "shop": {"quark": (6.0, 17_954, 1_418), "pi": (6.3, 27_089, 1_220)},
    "library": {"quark": (6.3, 21_102, 2_442), "pi": (6.7, 31_186, 2_085)},
    "job-queue": {"quark": (12.3, 50_641, 18_525), "pi": (7.0, 52_509, 12_248)},
    "four-modules": {"quark": (11.3, 66_551, 5_795), "pi": (7.7, 82_862, 9_545)},
}
HARD = ("job-queue", "four-modules")
NEW_TASKS = ("api-migration", "expr-eval", "invoice-trace", "lru-ttl")
# Side agents in four-modules (4 subagents, each a small fix): not in MEASURED, added here.
SUBAGENT_EXTRA = {"four-modules": 60_000}
MOMENTUM_FACTOR = 1.4
LOW, HIGH = 0.6, 1.8
# Per-request overhead in tokens if no request log is given (measured 2026-12-23 with the fake
# model: Quark 0.11.1, pi 1.11.0, OpenCode 2.6.7).
DEFAULT_OVERHEAD = {"quark": 3_084, "quark-momentum": 3_500, "pi": 1_569, "opencode": 6_697}


def overheads(log: Path | None) -> dict[str, int]:
    if log is None:
        return dict(DEFAULT_OVERHEAD)
    first: dict[str, list[int]] = defaultdict(list)
    for line in log.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        if not entry.get("task") or entry.get("messages", 0) > 2 or not entry.get("tools"):
            continue
        model = entry.get("model") or ""
        agent = model.removeprefix("fake-")
        if agent == "quark" and "goal" in (entry.get("tool_names") or []):
            agent = "quark-momentum"
        first[agent].append(entry["bytes"] // 4)
    found = {agent: round(statistics.mean(sizes)) for agent, sizes in first.items()}
    return {**DEFAULT_OVERHEAD, **found}


def per_task(task: str, overhead: dict[str, int]) -> dict[str, tuple[float, float, float]]:
    """(requests, context, output) per agent for one run of `task`."""
    if task in MEASURED:
        base = MEASURED[task]
    else:
        base = {
            agent: tuple(statistics.mean(MEASURED[t][agent][i] for t in HARD) for i in range(3))
            for agent in ("quark", "pi")
        }
    extra = SUBAGENT_EXTRA.get(task, 0)
    quark, pi = base["quark"], base["pi"]
    result = {
        "quark": (quark[0], quark[1] + extra, quark[2]),
        "pi": (pi[0], pi[1] + extra, pi[2]),
        # Same work as pi, but every request carries OpenCode's larger prompt and tool list.
        "opencode": (pi[0], pi[1] + extra + pi[0] * (overhead["opencode"] - overhead["pi"]), pi[2]),
    }
    req = quark[0] * MOMENTUM_FACTOR
    result["quark-momentum"] = (
        req,
        (quark[1] + extra) * MOMENTUM_FACTOR + req * (overhead["quark-momentum"] - overhead["quark"]),
        quark[2] * MOMENTUM_FACTOR,
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--requests", help="requests.jsonl from bench/e2e_fake.py (default: built-in overheads).")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--task", action="append", help="Only these tasks (default: all eight).")
    parser.add_argument("--agent", action="append", help="Only these agents (default: all four).")
    args = parser.parse_args()

    overhead = overheads(Path(args.requests) if args.requests else None)
    tasks = args.task or [*MEASURED, *NEW_TASKS]
    agents = args.agent or ["quark", "quark-momentum", "pi", "opencode"]
    totals = {agent: [0.0, 0.0, 0.0] for agent in agents}
    for task in tasks:
        estimate = per_task(task, overhead)
        for agent in agents:
            for i in range(3):
                totals[agent][i] += estimate[agent][i]

    print("Fixed tokens per request (system prompt + tools): " + ", ".join(f"{a} {overhead[a]:,}" for a in agents))
    print(f"\nOne run of {len(tasks)} tasks per agent, then x{args.reps} repetitions:\n")
    print("| Agent | Requests | Context in | Output | Context in x reps | Output x reps |")
    print("|---|---|---|---|---|---|")
    grand_in = grand_out = 0.0
    for agent in agents:
        req, ctx, out = totals[agent]
        grand_in += ctx * args.reps
        grand_out += out * args.reps
        print(f"| {agent} | {req:,.0f} | {ctx:,.0f} | {out:,.0f} | {ctx * args.reps:,.0f} | {out * args.reps:,.0f} |")
    print(
        f"\nFull run ({len(agents)} agents x {len(tasks)} tasks x {args.reps} reps = {len(agents) * len(tasks) * args.reps} runs): "
        f"about {grand_in / 1e6:.1f}M tokens in and {grand_out / 1e6:.2f}M out; "
        f"likely range {grand_in * LOW / 1e6:.1f}-{grand_in * HIGH / 1e6:.1f}M in, "
        f"{grand_out * LOW / 1e6:.2f}-{grand_out * HIGH / 1e6:.2f}M out."
    )
    print("Most of the input repeats the previous request, so with prompt caching most of it is billed as cache reads.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
