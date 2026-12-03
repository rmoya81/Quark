"""Startup overhead benchmark backing the "Startup time" section of the README.

No network calls and no API key needed: it only measures how long importing Quark's
own modules takes, and (if `tiktoken` is installed) the default system prompt's token
count. Run it with:

    python scripts/bench_startup.py
"""

from __future__ import annotations

import subprocess
import sys
import time

RUNS = 7

STAGES = {
    "python3 -c 'pass' (interpreter baseline)": "pass",
    "import httpx (Quark's only hard dependency)": "import httpx",
    "import quark.cli (quark chat's cold-start cost)": "import quark.cli",
    "import quark.tui (quark tui's cold-start cost, pulls in textual)": "import quark.tui",
}


def median_seconds(code: str, runs: int = RUNS) -> float:
    samples = []
    for _ in range(runs):
        start = time.perf_counter()
        subprocess.run([sys.executable, "-c", code], check=True, capture_output=True)
        samples.append(time.perf_counter() - start)
    samples.sort()
    return samples[len(samples) // 2]


def main() -> None:
    for label, code in STAGES.items():
        seconds = median_seconds(code)
        print(f"{label}: {seconds * 1000:.0f} ms (median of {RUNS} runs)")

    from quark.agent import DEFAULT_SYSTEM_PROMPT

    try:
        import tiktoken

        enc = tiktoken.get_encoding("cl100k_base")
        count = len(enc.encode(DEFAULT_SYSTEM_PROMPT))
        print(f"\nDefault system prompt: {count} tokens (cl100k_base; an approximation, same as the README's)")
    except ImportError:
        estimate = len(DEFAULT_SYSTEM_PROMPT) // 4
        print(f"\nDefault system prompt: ~{estimate} tokens (len//4 estimate; `pip install tiktoken` for a real count)")


if __name__ == "__main__":
    main()
