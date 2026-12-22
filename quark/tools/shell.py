from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from ..config import subprocess_env
from .approval import ApprovalCallback, approve_all, stdin_approver
from .base import Tool
from .cancel import is_cancelled
from .evidence import FileEvidence
from .sandbox import NETWORK_UNAVAILABLE_ERROR, SANDBOX_UNAVAILABLE_WARNING, find_sandbox, sandbox_argv
from .winshell import WindowsShell, find_windows_shell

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

    def permission_subject(self, arguments):
        return str(arguments.get("command") or "")
    description = (
        "Run a shell command in the workspace and return its output. Commands can't read input: "
        "pass flags such as -y or -m instead of waiting for a prompt. Each command needs user approval."
    )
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
        sandbox: bool = False,
        windows_shell: WindowsShell | None = None,
        network: bool = True,
    ):
        self.workspace = workspace
        self.confirm = confirm if confirm is not None else stdin_approver(SHELL_QUESTION, "--shell-mode auto")
        # Cutting the network needs the sandbox to enforce it.
        self.network = network
        self.sandbox = sandbox or not network
        self._warned_sandbox_unavailable = False
        if self.confirm is approve_all:
            self.description = self.description.replace(" Each command needs user approval.", "")
        if self.sandbox and find_sandbox():
            self.description += " Sandboxed: can write only inside the workspace."
            if not self.network:
                self.description += " No network access."
        self.windows_shell = windows_shell
        if self.windows_shell is None and os.name == "nt":
            self.windows_shell = find_windows_shell()
        if self.windows_shell is not None:
            self.description += self.windows_shell.description
        self.evidence = evidence if evidence is not None else FileEvidence()

    def _argv(self, command: str) -> tuple[list[str] | str, bool] | None:
        """The Popen target for `command`, and whether it needs shell=True. None
        when the network must be cut but there's no sandbox to cut it."""
        if self.sandbox:
            sandbox = find_sandbox()
            if sandbox is not None:
                return sandbox_argv(sandbox, command, self.workspace, network=self.network), False
            if not self.network:
                return None
            if not self._warned_sandbox_unavailable:
                print(SANDBOX_UNAVAILABLE_WARNING, file=sys.stderr)
                self._warned_sandbox_unavailable = True
        if self.windows_shell is not None:
            argv = self.windows_shell.argv(command)
            return argv, isinstance(argv, str)
        return command, True

    def run(self, command: str, timeout: int | None = None) -> str:
        timeout = int(timeout or DEFAULT_TIMEOUT)
        if not self.ask(command):
            return f"Error: command rejected by user: {command}"

        if is_cancelled():
            return "Error: command not run: stopped by the user"

        target = self._argv(command)
        if target is None:
            return NETWORK_UNAVAILABLE_ERROR
        argv, use_shell = target

        # A command can change any file, so nothing read before it can be trusted.
        self.evidence.clear()
        process = subprocess.Popen(
            argv,
            shell=use_shell,
            cwd=self.workspace,
            # Nobody can type into the command: one that waits for input gets end-of-file at once
            # instead of hanging until the timeout (or reading the keys meant for the TUI).
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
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
