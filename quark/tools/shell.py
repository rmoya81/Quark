from __future__ import annotations

import subprocess
from pathlib import Path

from .base import Tool


class RunShellTool(Tool):
    name = "run_shell"
    description = "Run a shell command in the workspace and return its output."
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Shell command."},
            "timeout": {"type": "integer", "description": "Timeout in seconds (default 30)."},
        },
        "required": ["command"],
    }

    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, command: str, timeout: int = 30) -> str:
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
