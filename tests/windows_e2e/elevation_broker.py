#!/usr/bin/env python3
"""CI only: plays the administrator who answers the UAC prompt for a standard user.

Runs as the runner's own account (an elevated administrator). standard_user.py, running as a
standard user, writes request.json (program and parameters, as ShellExecuteEx "runas" would
get them) into the shared folder; this runs it elevated, as this other account, and writes
done.json with the exit code. That is what happens on a real PC when an administrator types
their password in the prompt: the elevated program runs as them, not as the standard user.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

FOLDER = Path(sys.argv[1] if len(sys.argv) > 1 else r"C:\qt\elevate")


def main() -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + 3600
    while time.time() < deadline:
        request = FOLDER / "request.json"
        if request.is_file():
            try:
                data = json.loads(request.read_text(encoding="utf-8"))
            except ValueError:
                time.sleep(0.2)
                continue
            request.unlink()
            done = subprocess.run(f'"{data["program"]}" {data["parameters"]}', capture_output=True, text=True)
            print("elevated:", data["program"], "exit", done.returncode, done.stderr[-500:], flush=True)
            (FOLDER / "done.json").write_text(json.dumps({"code": done.returncode}), encoding="utf-8")
        if (FOLDER / "stop").exists():
            return
        time.sleep(0.2)


if __name__ == "__main__":
    main()
