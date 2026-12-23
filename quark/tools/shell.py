from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from contextlib import nullcontext
from pathlib import Path

from ..config import subprocess_env
from .approval import ApprovalCallback, approve_all, stdin_approver
from .base import Tool
from .cancel import is_cancelled
from .evidence import FileEvidence
from .netfilter import DOMAINS_UNAVAILABLE_ERROR, DomainProxy, describe as describe_domains, is_supported, normalize_domains
from .sandbox import (
    NETWORK_UNAVAILABLE_ERROR,
    SANDBOX_UNAVAILABLE_WARNING,
    WINDOWS_NETWORK_ERROR,
    find_sandbox,
    sandbox_argv,
)
from .winsandbox import launcher_argv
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
        allow_domains: list[str] | None = None,
    ):
        self.workspace = workspace
        self.confirm = confirm if confirm is not None else stdin_approver(SHELL_QUESTION, "--shell-mode auto")
        # Cutting the network, or limiting it to some domains, needs the sandbox to enforce it.
        # A cut network wins over a domain list.
        self.network = network
        self.allow_domains = normalize_domains(allow_domains or []) if network else []
        self.sandbox = sandbox or not network or bool(self.allow_domains)
        self._warned_sandbox_unavailable = False
        if self.confirm is approve_all:
            self.description = self.description.replace(" Each command needs user approval.", "")
        sandbox = find_sandbox() if self.sandbox else None
        if sandbox and sandbox[0] == "windows" and (not self.network or self.allow_domains):
            self.description += " Commands are refused: the network can't be cut on Windows."
        elif sandbox:
            self.description += " Sandboxed: can write only inside the workspace."
            if not self.network:
                self.description += " No network access."
            elif self.allow_domains:
                self.description += describe_domains(self.allow_domains)
        self.windows_shell = windows_shell
        if self.windows_shell is None and os.name == "nt":
            self.windows_shell = find_windows_shell()
        if self.windows_shell is not None:
            self.description += self.windows_shell.description
        self.evidence = evidence if evidence is not None else FileEvidence()

    @property
    def unavailable_error(self) -> str:
        """What to say when _argv returns None: the network rule can't be enforced here."""
        sandbox = find_sandbox()
        if sandbox is not None and sandbox[0] == "windows":
            return WINDOWS_NETWORK_ERROR
        return NETWORK_UNAVAILABLE_ERROR if not self.network else DOMAINS_UNAVAILABLE_ERROR

    def network_filter(self):
        """A context that runs the domain proxy for one command (see netfilter.py), giving
        the proxy, or None when the network isn't limited to some domains."""
        if not self.allow_domains or not is_supported(find_sandbox()):
            return nullcontext(None)
        return DomainProxy(self.allow_domains)

    def _argv(self, command: str, proxy: DomainProxy | None = None) -> tuple[list[str] | str, bool] | None:
        """The Popen target for `command`, and whether it needs shell=True. None
        when the network must be cut, or limited to some domains, but there's no
        sandbox to enforce it (or, for a domain list, no running proxy)."""
        if self.sandbox:
            sandbox = find_sandbox()
            if self.allow_domains and (proxy is None or not is_supported(sandbox)):
                return None
            if sandbox is not None and sandbox[0] == "windows":
                if not self.network:
                    return None  # only writes can be confined on Windows
                shell = self.windows_shell or find_windows_shell()
                return launcher_argv(self.workspace, shell.argv(command)), False
            if sandbox is not None:
                extra = {"proxy": proxy} if proxy is not None else {}
                return sandbox_argv(sandbox, command, self.workspace, network=self.network, **extra), False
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

        with self.network_filter() as proxy:
            return self._run(command, timeout, proxy)

    def _run(self, command: str, timeout: int, proxy: DomainProxy | None) -> str:
        target = self._argv(command, proxy)
        if target is None:
            return self.unavailable_error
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
        note = proxy.blocked_note() if proxy is not None else ""
        if note:
            output += ("\n" if output else "") + note
        if failure:
            return f"Error: command {failure}" + (f"\n{output.strip()}" if output.strip() else "")
        output += f"\n[exit code {process.returncode}]"
        return output.strip()
