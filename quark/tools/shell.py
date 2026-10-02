from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Callable

from .base import Tool
from .evidence import FileEvidence

ApprovalCallback = Callable[[str], bool]


def _confirm_via_stdin(command: str) -> bool:
    """Prompts on the terminal before running a command. Without a tty there's
    nobody to ask, so the command is rejected; use --shell-mode auto to script it."""
    if not sys.stdin.isatty():
        print(
            f"run_shell: no terminal to approve `{command}`; rejected (use --shell-mode auto to allow it).",
            file=sys.stderr,
        )
        return False
    answer = input(f"Run shell command? `{command}` [y/N] ").strip().lower()
    return answer in ("y", "yes")


def approve_all(command: str) -> bool:
    return True


class RunShellTool(Tool):
    name = "run_shell"
    description = "Run a shell command in the workspace and return its output. Each command needs user approval."
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Shell command."},
            "timeout": {"type": "integer", "description": "Timeout in seconds (default 30)."},
        },
        "required": ["command"],
    }

    def __init__(
        self,
        workspace: Path,
        confirm: ApprovalCallback | None = None,
        evidence: FileEvidence | None = None,
    ):
        self.workspace = workspace
        self.confirm = confirm if confirm is not None else _confirm_via_stdin
        if self.confirm is approve_all:
            self.description = "Run a shell command in the workspace and return its output."
        self.evidence = evidence if evidence is not None else FileEvidence()

    def run(self, command: str, timeout: int = 30) -> str:
        if not self.confirm(command):
            return f"Error: command rejected by user: {command}"

        # A command can change any file, so nothing read before it can be trusted.
        self.evidence.clear()
        try:
            result = subprocess.run(
                command,
                shell=True,
                cwd=self.workspace,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return f"Error: command timed out after {timeout}s"

        output = result.stdout
        if result.stderr:
            output += ("\n" if output else "") + result.stderr
        output += f"\n[exit code {result.returncode}]"
        return output.strip()
