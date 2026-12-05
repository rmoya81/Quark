"""Optional confinement for run_shell: bubblewrap (bwrap) on Linux, Seatbelt
(sandbox-exec) on macOS.

run_shell's other guardrails (approval, timeout, workspace as cwd) don't stop a
command from writing anywhere the real OS user can: $HOME, /etc, another
project. Sandboxing wraps the command so it can read anything it could before,
but can only write inside the workspace (plus temporary files).

- Linux: the whole filesystem is bind-mounted read-only, then the workspace is
  re-bound read-write on top, with a throwaway /tmp.
- macOS: a Seatbelt profile denies every file write except under the
  workspace, the system temp directories and the usual /dev nodes.

Network stays shared with the host by default, since most shell commands
(package installs, git, curl) need it. With the network cut (--shell-network
off) the command also gets no network at all: a fresh network namespace on
Linux (`--unshare-net`, only a loopback of its own), and `(deny network*)` on
macOS. A network cut is never silently skipped: if no sandbox is available the
command is refused instead of run with the network on.

Without a sandbox (Windows, Linux without bwrap) and with the network on,
run_shell warns once and runs unsandboxed, same as before this existed."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"

SANDBOX_UNAVAILABLE_WARNING = (
    "run_shell sandboxing was requested (--shell-sandbox) but no sandbox is available here "
    "(bubblewrap 'bwrap' on Linux, sandbox-exec on macOS), so commands run unsandboxed. On "
    "Linux, install it (e.g. `apt install bubblewrap`, `dnf install bubblewrap`) for "
    "filesystem write confinement."
)
# Kept for callers that imported the old name.
BWRAP_UNAVAILABLE_WARNING = SANDBOX_UNAVAILABLE_WARNING

NETWORK_UNAVAILABLE_ERROR = (
    "Error: command not run: the network is cut for run_shell (--shell-network off), but no "
    "sandbox is available here to enforce it (bubblewrap 'bwrap' on Linux, sandbox-exec on "
    "macOS). Install bubblewrap, or allow the network with --shell-network on."
)


def bwrap_path() -> str | None:
    return shutil.which("bwrap")


def sandbox_exec_path() -> str | None:
    if sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC):
        return SANDBOX_EXEC
    return None


def find_sandbox() -> tuple[str, str] | None:
    """The sandbox available on this machine, as (kind, executable): kind is
    "bwrap" or "seatbelt". None when there isn't one."""
    if sys.platform == "darwin":
        sandbox_exec = sandbox_exec_path()
        return ("seatbelt", sandbox_exec) if sandbox_exec else None
    if sys.platform.startswith("linux"):
        bwrap = bwrap_path()
        return ("bwrap", bwrap) if bwrap else None
    return None


def build_sandboxed_argv(bwrap: str, command: str, workspace: Path, network: bool = True) -> list[str]:
    """The argv to run `command` (via `sh -c`) inside a bubblewrap sandbox rooted
    at the real filesystem, read-only, with `workspace` the one writable path.
    With network=False the command also gets its own empty network namespace."""
    root = str(workspace)
    argv = [
        bwrap,
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
        "--bind", root, root,
        "--chdir", root,
        "--unshare-pid",
    ]
    if not network:
        argv.append("--unshare-net")
    argv += ["--die-with-parent", "sh", "-c", command]
    return argv


def seatbelt_profile(network: bool = True) -> str:
    """The Seatbelt (SBPL) profile: everything allowed except file writes outside
    the WORKSPACE/TMPDIR parameters, temp dirs and /dev, and optionally network."""
    lines = [
        "(version 1)",
        "(allow default)",
        "(deny file-write*)",
        "(allow file-write*",
        '    (subpath (param "WORKSPACE"))',
        '    (subpath (param "TMPDIR"))',
        '    (subpath "/private/tmp")',
        '    (subpath "/private/var/folders")',
        '    (literal "/dev/null")',
        '    (literal "/dev/zero")',
        '    (literal "/dev/dtracehelper")',
        '    (regex #"^/dev/tty")',
        '    (regex #"^/dev/fd/"))',
    ]
    if not network:
        lines.append("(deny network*)")
    return "\n".join(lines) + "\n"


def build_seatbelt_argv(sandbox_exec: str, command: str, workspace: Path, network: bool = True) -> list[str]:
    """The argv to run `command` (via `sh -c`) under sandbox-exec with
    seatbelt_profile(). Seatbelt matches real paths (/var is /private/var), so
    the workspace and temp dir are passed resolved."""
    return [
        sandbox_exec,
        "-p", seatbelt_profile(network),
        "-D", f"WORKSPACE={os.path.realpath(workspace)}",
        "-D", f"TMPDIR={os.path.realpath(tempfile.gettempdir())}",
        "sh", "-c", command,
    ]


def sandbox_argv(sandbox: tuple[str, str], command: str, workspace: Path, network: bool = True) -> list[str]:
    kind, executable = sandbox
    if kind == "seatbelt":
        return build_seatbelt_argv(executable, command, workspace, network)
    return build_sandboxed_argv(executable, command, workspace, network)
