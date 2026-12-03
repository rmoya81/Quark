"""Optional filesystem confinement for run_shell, using bubblewrap (bwrap) on Linux.

run_shell's other guardrails (approval, timeout, workspace as cwd) don't stop a
command from writing anywhere the real OS user can: $HOME, /etc, another
project. Sandboxing wraps the command so the whole filesystem is bind-mounted
read-only, then the workspace is re-bound read-write on top of that — the
command can read anything it could before, but can only write inside the
workspace (plus its own throwaway /tmp). Network stays shared with the host,
since most shell commands (package installs, git, curl) need it; this closes
off accidental or malicious writes outside the workspace, not exfiltration.

Linux-only, and only when bwrap is installed; elsewhere run_shell just runs
unsandboxed, same as before this existed."""

from __future__ import annotations

import shutil
from pathlib import Path

BWRAP_UNAVAILABLE_WARNING = (
    "run_shell sandboxing was requested (--shell-sandbox) but 'bwrap' (bubblewrap) isn't "
    "installed or isn't on PATH, so commands run unsandboxed. Install it (e.g. `apt install "
    "bubblewrap`, `dnf install bubblewrap`) for filesystem write confinement."
)


def bwrap_path() -> str | None:
    return shutil.which("bwrap")


def build_sandboxed_argv(bwrap: str, command: str, workspace: Path) -> list[str]:
    """The argv to run `command` (via `sh -c`) inside a bubblewrap sandbox rooted
    at the real filesystem, read-only, with `workspace` the one writable path."""
    root = str(workspace)
    return [
        bwrap,
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
        "--bind", root, root,
        "--chdir", root,
        "--unshare-pid",
        "--die-with-parent",
        "sh", "-c", command,
    ]
