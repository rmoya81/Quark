#!/usr/bin/env python3
"""Drives Quark end to end through `quark chat --json` and the scripted fake model, on
Windows with `quark sandbox setup` done, and checks what sandboxed run_shell commands can and
can't do. Prints one line per check and exits 1 if any failed.

    python tests/windows_e2e/run_checks.py --quark C:\\path\\quark.exe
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
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Quark:
    def __init__(self, command: list[str], port: int, workspace: Path):
        self.command, self.port, self.workspace = command, port, workspace

    def run(self, shell_command: str, *flags: str, timeout: int = 600) -> str:
        argv = [*self.command, "--provider", "custom", "--base-url", f"http://127.0.0.1:{self.port}/v1",
                "--model", "fake", "--api-key", "x", "--shell-mode", "auto", "--shell-sandbox",
                "--workspace", str(self.workspace), "--session", "e2e-" + uuid.uuid4().hex[:8], *flags, "chat", "--json", "RUN: " + shell_command]
        # As on an ordinary PC: the runner sets these to its own folders (npm's cache in C:\\npm,
        # Rust's toolchain named explicitly), which a normal install doesn't.
        env = {k: v for k, v in os.environ.items() if k.upper() not in ("NPM_CONFIG_CACHE", "CARGO_HOME", "RUSTUP_HOME")}
        done = subprocess.run(argv, cwd=self.workspace, env=env, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
        outputs = []
        for line in done.stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "tool_end":
                outputs.append(event.get("output") or "")
        if not outputs:
            return f"(no tool output; exit {done.returncode})\n{done.stdout[-2000:]}\n{done.stderr[-2000:]}"
        return "\n".join(outputs)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--quark", nargs="+", required=True, help="the quark command (exe, or python -m quark)")
    parser.add_argument("--skip", nargs="*", default=[], help="checks to leave out")
    args = parser.parse_args()

    port = free_port()
    model = subprocess.Popen([sys.executable, str(HERE / "fake_shell_model.py"), "--port", str(port)])
    time.sleep(2)
    workspace = Path(tempfile.mkdtemp(prefix="quark-e2e-")) / "project"
    workspace.mkdir()
    quark = Quark(args.quark, port, workspace)
    secret = Path.home() / f"quark-secret-{uuid.uuid4().hex[:8]}.txt"
    secret.write_text("secret", encoding="utf-8")
    outside = Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / f"quark-outside-{uuid.uuid4().hex[:8]}.txt"
    off = ("--shell-network", "off")
    # Python's urllib (OpenSSL): Windows' own TLS (schannel, used by Git Bash's curl and
    # PowerShell) can't work inside the sandbox; see the known limits in docs/permissions.md.
    probe = "python -c \"import urllib.request as u; u.urlopen('{}', timeout=15)\" && echo NET-OPEN || echo NET-CLOSED"

    checks = [
        ("whoami, network off", "whoami", off, lambda o: "quarksandboxoff" in o.lower()),
        ("whoami, network on", "whoami", (), lambda o: "quarksandboxon" in o.lower()),
        ("internet cut, network off", probe.format("https://github.com"), off, lambda o: "NET-CLOSED" in o),
        ("internet works, network on", probe.format("https://github.com"), (), lambda o: "NET-OPEN" in o),
        ("allowed domain gets through", probe.format("https://github.com"), ("--shell-allow-domain", "github.com"), lambda o: "NET-OPEN" in o),
        ("other domain refused", probe.format("https://example.com"), ("--shell-allow-domain", "github.com"), lambda o: "NET-CLOSED" in o),
        ("home folder hidden", f'cat "{secret.as_posix()}" && echo READ-OK || echo READ-DENIED', (), lambda o: "READ-DENIED" in o and "READ-OK" not in o),
        ("workspace writable", "echo hi > made.txt && cat made.txt", off, lambda o: "hi" in o and (workspace / "made.txt").is_file()),
        ("outside not writable", f'echo x > "{outside.as_posix()}" && echo WROTE || echo WRITE-DENIED', off, lambda o: "WRITE-DENIED" in o and not outside.exists()),
        ("python runs", 'python -c "print(6*7)"', off, lambda o: "42" in o),
        ("git commit", "git init -q r && cd r && git -c user.email=a@b.c -c user.name=a commit -q --allow-empty -m x && git log --oneline | wc -l", off, lambda o: "\n1" in "\n" + o.strip()),
        ("git over https", "git ls-remote https://github.com/octocat/Hello-World HEAD", (), lambda o: "HEAD" in o and "[exit code 0]" in o),
        ("git over https, only github", "git ls-remote https://github.com/octocat/Hello-World HEAD", ("--shell-allow-domain", "github.com"), lambda o: "HEAD" in o and "[exit code 0]" in o),
        ("powershell runs", 'powershell -NoProfile -NonInteractive -Command "Write-Output (6*7)"', off, lambda o: "42" in o),
        ("npm runs", "npm --version", off, lambda o: "[exit code 0]" in o),
        ("npm install, network on", "mkdir -p n1 && cd n1 && npm init -y >/dev/null && npm install --no-audit --no-fund --cache \"$LOCALAPPDATA/npm-cache\" is-number && node -e \"console.log('IS', require('is-number')(5))\"", (), lambda o: "IS true" in o),
        ("npm install, only the registry", "mkdir -p n2 && cd n2 && npm init -y >/dev/null && npm install --no-audit --no-fund --cache \"$LOCALAPPDATA/npm-cache\" is-number && node -e \"console.log('IS', require('is-number')(5))\"", ("--shell-allow-domain", "registry.npmjs.org"), lambda o: "IS true" in o),
        ("cargo runs", "cargo --version", off, lambda o: "[exit code 0]" in o),
        ("cargo build offline", "cargo new --vcs none hello -q && cd hello && cargo build --offline -q && ./target/debug/hello", off, lambda o: "Hello, world!" in o),
    ]
    # Credentials in a folder opened to the sandbox (~/.cargo, for its toolchain) stay closed:
    # the file made before setup (the workflow writes one), then one made after it.
    cargo_home = Path.home() / ".cargo"
    credentials = cargo_home / "credentials.toml"
    read_credentials = f'cat "{credentials.as_posix()}" && echo CRED-READ || echo CRED-DENIED'
    if cargo_home.is_dir():
        checks[0:0] = [
            ("cargo credentials closed (made before setup)" if credentials.is_file() else "cargo credentials closed (none before setup)",
             read_credentials, (), lambda o: "CRED-DENIED" in o and "CRED-READ" not in o and "SECRET-TOKEN" not in o),
        ]
        checks.append(("cargo credentials closed (made after setup)", "__recreate__" + read_credentials, (),
                       lambda o: "CRED-DENIED" in o and "CRED-READ" not in o and "SECRET-TOKEN" not in o))
        checks.append(("cargo build with credentials present", "cargo new --vcs none hello2 -q && cd hello2 && cargo build --offline -q && ./target/debug/hello2", off, lambda o: "Hello, world!" in o))
    failed = 0
    try:
        for name, command, flags, ok in checks:
            if name in args.skip:
                print(f"SKIP  {name}")
                continue
            if command.startswith("__recreate__"):
                command = command[len("__recreate__"):]
                credentials.unlink(missing_ok=True)  # as `cargo login` would: a new file
                credentials.write_text('[registry]\ntoken = "SECRET-TOKEN-after"\n', encoding="utf-8")
            output = quark.run(command, *flags)
            good = ok(output)
            failed += not good
            print(f"{'PASS' if good else 'FAIL'}  {name}")
            if not good:
                print("      " + output.replace("\n", "\n      ")[:3000])
            sys.stdout.flush()
    finally:
        model.terminate()
        secret.unlink(missing_ok=True)
    print(f"{len(checks) - failed - len(args.skip)} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
