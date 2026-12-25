"""Grades saved runs again with the current hidden tests, from their diffs alone.

    python bench/regrade.py bench/published/2026-12-25-glm-5.3-flash

For every line of RESULTS/results.jsonl it copies the task's starting workspace, applies
RESULTS/diffs/<agent>-<task>-<rep>.diff and grades it exactly as run.py does (hidden tests, then
the workspace's own tests). It prints the runs whose verdict changed and a table of solved runs,
so anyone can check a published result, or see what a fix to a hidden test changes.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run  # noqa: E402


def regrade(results_dir: Path, tasks: set[str] | None = None) -> list[dict]:
    rows = []
    for line in (results_dir / "results.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        saved = json.loads(line)
        if tasks and saved["task"] not in tasks:
            continue
        diff = results_dir / "diffs" / f"{saved['agent']}-{saved['task']}-{saved['rep']}.diff"
        parent = Path(tempfile.mkdtemp(prefix="bench-regrade-"))
        try:
            workspace = run.prepare_workspace(saved["task"], parent)
            text = diff.read_text(encoding="utf-8") if diff.is_file() else ""
            if text.strip():
                applied = subprocess.run(
                    ["git", "apply", "--whitespace=nowarn", str(diff.resolve())], cwd=workspace, capture_output=True, text=True
                )
                if applied.returncode != 0:
                    raise SystemExit(f"{diff.name} doesn't apply: {applied.stderr.strip()}")
            result = run.RunResult(saved["agent"], saved["task"], saved["rep"], None, False, 0.0)
            run.grade(saved["task"], workspace, result)
        finally:
            shutil.rmtree(parent, ignore_errors=True)
        rows.append({**{k: saved[k] for k in ("agent", "task", "rep")}, "saved": saved["solved"], "now": result.solved})
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("results", type=Path, help="a results folder with results.jsonl and diffs/")
    parser.add_argument("--task", action="append", help="only this task (repeatable)")
    args = parser.parse_args()
    rows = regrade(args.results, set(args.task) if args.task else None)
    for row in rows:
        if row["saved"] != row["now"]:
            print(f"changed: {row['agent']} {row['task']} rep {row['rep']}: {row['saved']} -> {row['now']}")
    table: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    for row in rows:
        cell = table[(row["task"], row["agent"])]
        cell[0] += row["now"]
        cell[1] += 1
    print("\n| Task | Agent | Solved |\n|---|---|---|")
    for (task, agent), (solved, total) in sorted(table.items()):
        print(f"| {task} | {agent} | {solved}/{total} |")


if __name__ == "__main__":
    main()
