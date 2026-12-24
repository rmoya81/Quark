"""How heavy Quark is: start time, memory and size, and a check that they don't grow unnoticed.

Small and quick to start is the point of Quark, and every feature added makes it a little
heavier. This measures what a user feels, in fresh processes, offline and without an API key:

  version  `quark --version`
  help     `quark --help`
  chat     `quark chat "hello"` answered by a local fake model (one whole turn, then exit)
  tui      `quark` until the terminal UI is painted for the first time (headless)
  serve    `quark serve` until it says it's ready: each conversation open in `quark web`, the
           desktop app or the phone is one of these processes

For each: the median time (wall clock and CPU, which a busy machine disturbs less), peak memory (RSS) and how many modules were imported, plus which
heavy packages were imported that shouldn't be (httpx before the first request, textual
outside the TUI, the web server outside `quark web`). And the size of the `quark` package.

    python scripts/footprint.py             # print the numbers
    python scripts/footprint.py --json      # the same, as JSON
    python scripts/footprint.py --check     # compare with scripts/footprint-budget.json

`--check` fails (exit 1) when a forbidden module is imported, or a number goes over its
budget: module counts and size exactly, memory with 10% room, and time with `--slack` room
(default 1.5x: machines differ, and a shared CI runner more than most). When a change makes Quark heavier on purpose, raise the budget in
the same commit and say why.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MEMORY_SLACK = 1.1  # peak memory hardly changes between machines of one system
BUDGET = Path(__file__).with_name("footprint-budget.json")

# Run in each measured process: Quark's own main() with these arguments. It writes the names of
# the modules loaded (when main() ends, or at the TUI's first paint) to the file in QUARK_FOOTPRINT_OUT.
RUNNER = r"""
import os, sys
out = os.environ["QUARK_FOOTPRINT_OUT"]

def dump():
    with open(out, "w") as f:
        f.write("\n".join(sorted(sys.modules)))

argv = sys.argv[1:]
tui = argv[:1] == ["--tui"]
if tui:
    argv = argv[1:]
    from textual.app import App
    run = App.run
    def headless(self, *args, **kwargs):
        async def painted(pilot):
            await pilot.pause()
            dump()
            print("QUARK-FOOTPRINT-PAINTED", flush=True)
            self.exit()
        return run(self, headless=True, auto_pilot=painted, size=(100, 30))
    App.run = headless
from quark.cli import main
try:
    code = main(argv)
finally:  # also when argparse exits (--version, --help)
    if not tui:
        dump()
sys.stdout.flush()
os._exit(code or 0)  # what's left is the interpreter tearing down: not Quark's start
"""

FAKE_MODEL_ARGS = ["--provider", "openai", "--api-key", "footprint", "--model", "fake", "--no-stream"]

SCENARIOS = {
    "version": ["--version"],
    "help": ["--help"],
    "chat": [*FAKE_MODEL_ARGS, "chat", "hello"],
    "tui": ["--tui", *FAKE_MODEL_ARGS],
    "serve": [*FAKE_MODEL_ARGS, "serve"],
}
# Timed until this line is printed rather than until the process ends.
READY = {"tui": "QUARK-FOOTPRINT-PAINTED", "serve": '{"event": "ready"'}

# Imported by a scenario, these mean something heavy stopped being lazy.
FORBIDDEN = {
    "version": ["httpx", "textual", "quark.webui", "quark.server"],
    "help": ["httpx", "textual", "quark.webui", "quark.server"],
    "chat": ["textual", "quark.webui", "quark.server", "quark.tui"],
    "tui": ["httpx", "quark.webui", "quark.server", "quark.telegram"],
    "serve": ["textual", "quark.webui", "quark.tui", "quark.telegram"],
}


class FakeModel(BaseHTTPRequestHandler):
    """Answers every chat completion with "ok", as an OpenAI-compatible server would."""

    def log_message(self, *args) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - http.server's name
        self.rfile.read(int(self.headers.get("content-length") or 0))
        body = json.dumps({
            "id": "footprint", "object": "chat.completion", "model": "fake",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11},
        }).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _run_once(argv: list[str], env: dict, cwd: Path, out: Path, ready: str | None) -> tuple[float, float | None, float | None]:
    """(seconds until it prints `ready` or exits, peak RSS in MB, CPU seconds) of one process;
    the last two are None where the system doesn't tell (Windows)."""
    out.unlink(missing_ok=True)
    errors = out.with_name("stderr.txt")
    with errors.open("w") as stderr:
        start = time.perf_counter()
        proc = subprocess.Popen(
            [sys.executable, "-c", RUNNER, *argv], cwd=cwd, env={**env, "QUARK_FOOTPRINT_OUT": str(out)},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr, text=True,
        )
        elapsed = None
        for line in proc.stdout:
            if ready and line.startswith(ready):
                elapsed = time.perf_counter() - start
                ready = None  # keep reading, so the process never waits on a full pipe
        if hasattr(os, "wait4"):
            _, status, usage = os.wait4(proc.pid, 0)
            proc.returncode = os.waitstatus_to_exitcode(status)
            # Linux reports KB, macOS bytes.
            rss = usage.ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024)
            cpu = usage.ru_utime + usage.ru_stime
        else:  # Windows: time only
            proc.wait()
            rss = cpu = None
        if elapsed is None:
            elapsed = time.perf_counter() - start
        proc.stdout.close()
    if proc.returncode != 0 or not out.is_file():
        raise RuntimeError(f"quark {' '.join(argv)} failed ({proc.returncode}):\n{errors.read_text()}")
    return elapsed, rss, cpu


def measure(runs: int) -> dict:
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    results: dict = {"python": sys.version.split()[0], "platform": sys.platform, "runs": runs, "scenarios": {}}
    try:
        with tempfile.TemporaryDirectory(prefix="quark-footprint-") as tmp:
            home = Path(tmp) / "home"
            project = Path(tmp) / "project"
            home.mkdir()
            project.mkdir()
            env = {
                k: v for k, v in os.environ.items()
                if not k.startswith(("QUARK_", "OPENAI_", "ANTHROPIC_")) and k not in ("PYTHONPATH",)
            }
            env.update({
                "HOME": str(home), "USERPROFILE": str(home),  # no saved config, sessions or plugins
                "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "",
                "QUARK_BASE_URL": f"http://127.0.0.1:{server.server_address[1]}/v1",
                "QUARK_UPDATE_CHECK": "off", "NO_COLOR": "1", "TERM": "dumb",
            })
            out = Path(tmp) / "modules.txt"
            # One run first, not counted: it writes the .pyc files a real install already has.
            for name, argv in SCENARIOS.items():
                _run_once(argv, env, project, out, READY.get(name))
            for name, argv in SCENARIOS.items():
                times, rss, cpu = [], [], []
                for _ in range(runs):
                    seconds, peak, cpu_seconds = _run_once(argv, env, project, out, READY.get(name))
                    times.append(seconds * 1000)
                    if peak is not None:
                        rss.append(peak)
                        cpu.append(cpu_seconds * 1000)
                modules = out.read_text().split()
                results["scenarios"][name] = {
                    "ms": round(statistics.median(times)),
                    "cpu_ms": round(statistics.median(cpu)) if cpu else None,
                    "rss_mb": round(statistics.median(rss), 1) if rss else None,
                    "modules": len(modules),
                    "quark_modules": sum(1 for m in modules if m == "quark" or m.startswith("quark.")),
                    "forbidden": [m for m in FORBIDDEN[name] if m in modules],
                }
    finally:
        server.shutdown()
    results["package"] = package_size()
    return results


def package_size() -> dict:
    """What the `quark` package adds to an install: its files (no caches) and lines of Python."""
    total = lines = 0
    for path in (ROOT / "quark").rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        total += path.stat().st_size
        if path.suffix == ".py":
            with path.open("rb") as f:
                lines += sum(1 for _ in f)
    return {"kb": round(total / 1024), "python_lines": lines}


def check(results: dict, budget: dict, slack: float) -> list[str]:
    problems = []
    for name, got in results["scenarios"].items():
        want = budget["scenarios"].get(name, {})
        if got["forbidden"]:
            problems.append(f"{name}: imports {', '.join(got['forbidden'])} (should load only when used)")
        if "modules" in want and got["modules"] > want["modules"]:
            problems.append(f"{name}: {got['modules']} modules imported, budget {want['modules']}")
        if "ms" in want and got["ms"] > want["ms"] * slack:
            problems.append(f"{name}: {got['ms']} ms, budget {want['ms']} ms (x{slack} = {want['ms'] * slack:.0f})")
        if got.get("cpu_ms") is not None and "cpu_ms" in want and got["cpu_ms"] > want["cpu_ms"] * slack:
            problems.append(f"{name}: {got['cpu_ms']} ms of CPU, budget {want['cpu_ms']} ms (x{slack})")
        if got["rss_mb"] is not None and "rss_mb" in want and got["rss_mb"] > want["rss_mb"] * MEMORY_SLACK:
            problems.append(f"{name}: {got['rss_mb']} MB, budget {want['rss_mb']} MB (+10%)")
    for key, value in results["package"].items():
        limit = budget.get("package", {}).get(key)
        if limit is not None and value > limit:
            problems.append(f"package: {key} = {value}, budget {limit}")
    return problems


def print_table(results: dict, budget: dict | None) -> None:
    print(f"Python {results['python']} on {results['platform']}, median of {results['runs']} runs")
    print(f"{'':8} {'time':>8} {'CPU':>8} {'memory':>9} {'modules':>8} {'quark':>6}")
    for name, got in results["scenarios"].items():
        rss = f"{got['rss_mb']:.1f} MB" if got["rss_mb"] is not None else "-"
        cpu = f"{got['cpu_ms']} ms" if got["cpu_ms"] is not None else "-"
        line = f"{name:8} {got['ms']:>5} ms {cpu:>8} {rss:>9} {got['modules']:>8} {got['quark_modules']:>6}"
        want = (budget or {}).get("scenarios", {}).get(name)
        if want:
            line += f"   (budget {want.get('ms')} ms, {want.get('cpu_ms')} ms, {want.get('rss_mb')} MB, {want.get('modules')})"
        if got["forbidden"]:
            line += f"   imports {', '.join(got['forbidden'])}!"
        print(line)
    package = results["package"]
    print(f"package  {package['kb']} KB, {package['python_lines']} lines of Python")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=int, default=7, help="Runs per scenario (default 7).")
    parser.add_argument("--json", action="store_true", help="Print the results as JSON.")
    parser.add_argument("--check", action="store_true", help=f"Fail if over the budget in {BUDGET.name}.")
    parser.add_argument("--slack", type=float, default=1.5, help="Room for time in --check (default 1.5).")
    args = parser.parse_args()
    results = measure(args.runs)
    budget = json.loads(BUDGET.read_text()) if BUDGET.is_file() else None
    if args.json:
        print(json.dumps(results, indent=2))
    else:
        print_table(results, budget)
    if not args.check:
        return 0
    if budget is None:
        print(f"No budget file at {BUDGET}", file=sys.stderr)
        return 1
    problems = check(results, budget, args.slack)
    for problem in problems:
        print(f"Too heavy: {problem}", file=sys.stderr)
    if not problems:
        print("Within budget.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
