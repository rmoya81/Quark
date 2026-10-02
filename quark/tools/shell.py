from __future__ import annotations

import subprocess
from pathlib import Path

from .approval import ApprovalCallback, approve_all, stdin_approver
from .base import Tool
from .evidence import FileEvidence

SHELL_QUESTION = "Run shell command?"


class RunShellTool(Tool):
    name = "run_shell"
    approval_question = SHELL_QUESTION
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
        self.confirm = confirm if confirm is not None else stdin_approver(SHELL_QUESTION, "--shell-mode auto")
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
