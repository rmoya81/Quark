#!/usr/bin/env python3
"""`quark sandbox setup` by a Windows user who is NOT an administrator, then the end-to-end
checks, then `quark sandbox remove`. CI only (windows-sandbox.yml): it runs as a standard
account the workflow creates.

On a real PC a standard user gets the UAC prompt and an administrator types their password
there, so the elevated part runs as that other, administrator account. Nobody can type in a
prompt here, so run_elevated hands the same program and parameters to elevation_broker.py,
which runs them as the runner's own administrator account. Everything else (where the files
go, who reads and writes them, DPAPI, the grants, the commands themselves) is Quark's own
code, run as the standard user.
"""

from __future__ import annotations

import ctypes
import getpass
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from quark.tools import winusers

BROKER = Path(r"C:\qt\elevate")


def run_elevated_by_broker(program: str, parameters: str) -> int | None:
    (BROKER / "done.json").unlink(missing_ok=True)
    (BROKER / "request.json").write_text(json.dumps({"program": program, "parameters": parameters}), encoding="utf-8")
    deadline = time.time() + 300
    while time.time() < deadline:
        try:
            return json.loads((BROKER / "done.json").read_text(encoding="utf-8"))["code"]
        except (OSError, ValueError, KeyError):
            time.sleep(0.2)
    return None


def main() -> int:
    print("running as", getpass.getuser(), "administrator:", bool(ctypes.windll.shell32.IsUserAnAdmin()), flush=True)
    if ctypes.windll.shell32.IsUserAnAdmin():
        print("FAIL: this must run as a standard user")
        return 1
    winusers.run_elevated = run_elevated_by_broker
    lines: list[str] = []
    code = winusers.setup(lines.append)
    print("\n".join(lines), flush=True)
    if code != 0:
        return 1
    scripts = str(Path(sys.executable).parent)
    os.environ["PATH"] = scripts + os.pathsep + os.environ.get("PATH", "")
    checks = subprocess.run([sys.executable, str(Path(__file__).with_name("run_checks.py")),
                             "--quark", str(Path(scripts) / "quark.exe"), *sys.argv[1:]])
    lines.clear()
    removed = winusers.remove(lines.append)
    print("\n".join(lines))
    names = subprocess.run(["net", "user"], capture_output=True, text=True).stdout
    gone = winusers.OFFLINE_NAME not in names and winusers.ONLINE_NAME not in names
    print("accounts removed:", gone)
    return 0 if checks.returncode == 0 and removed == 0 and gone else 1


if __name__ == "__main__":
    sys.exit(main())
