from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

from ..config import subprocess_env
from .approval import ApprovalCallback, approve_all, stdin_approver
from .base import Tool
from .cancel import is_cancelled
from .evidence import FileEvidence

SHELL_QUESTION = "Run shell command?"
# Test suites and builds often take more than half a minute.
DEFAULT_TIMEOUT = 120

# The command runs in its own process group so a timeout or Esc can stop everything it started.
_NEW_GROUP = (
    {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
)


def _kill_tree(process: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        process.kill()


class RunShellTool(Tool):
    name = "run_shell"
    approval_question = SHELL_QUESTION
    description = "Run a shell command in the workspace and return its output. Each command needs user approval."
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Shell command."},
            "timeout": {"type": "integer", "description": f"Timeout in seconds (default {DEFAULT_TIMEOUT})."},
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

    def run(self, command: str, timeout: int | None = None) -> str:
        timeout = int(timeout or DEFAULT_TIMEOUT)
        if not self.confirm(command):
            return f"Error: command rejected by user: {command}"

        if is_cancelled():
            return "Error: command not run: stopped by the user"

        # A command can change any file, so nothing read before it can be trusted.
        self.evidence.clear()
        process = subprocess.Popen(
            command,
            shell=True,
            cwd=self.workspace,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=subprocess_env(),
            **_NEW_GROUP,
        )

        deadline = time.monotonic() + timeout
        failure = ""
        while True:
            try:
                stdout, stderr = process.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if is_cancelled():
                    failure = "stopped by the user"
                elif time.monotonic() >= deadline:
                    failure = f"timed out after {timeout}s"
                else:
                    continue
                _kill_tree(process)
                stdout, stderr = process.communicate()
                break

        output = stdout or ""
        if stderr:
            output += ("\n" if output else "") + stderr
        if failure:
            return f"Error: command {failure}" + (f"\n{output.strip()}" if output.strip() else "")
        output += f"\n[exit code {process.returncode}]"
        return output.strip()
