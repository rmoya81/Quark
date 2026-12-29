from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import sys
import time
from contextlib import nullcontext
from pathlib import Path

from ..config import subprocess_env
from .approval import ApprovalCallback, approve_all, stdin_approver
from .base import Tool
from .cancel import is_cancelled
from .evidence import FileEvidence
from . import pathgrants
from .base import _rules_state, timed_ask

# Set while a command approved for running isolated (Momentum) runs: it then runs sandboxed,
# with the network and environment below.
_isolated_state = threading.local()

# The network of a command Momentum runs without asking: "@dev" (package registries and code
# hosts), "on", "off", or a list of domains and presets (netfilter.PRESETS).
ISOLATED_NETWORK = "@dev"
# Variables a command nobody approved doesn't get: tokens and keys in the environment, and the
# agents that sign or log in for you (ssh-agent, gpg-agent).
ISOLATED_ENV_DROP = re.compile(
    r"(TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|_AUTH\b|^AUTH_|"
    r"^SSH_AUTH_SOCK$|^SSH_AGENT_PID$|^GPG_AGENT_INFO$|^GNUPGHOME$|^VAULT_|^NPM_CONFIG__)",
    re.IGNORECASE,
)


# Where package managers keep their caches, for a command nobody approved: the home folder is
# read-only in the sandbox, so `npm install` couldn't even start. Each workspace gets its own
# cache (isolated_cache_dir), writable only by its own commands: a task can't poison the user's
# caches or another task's, and nothing in the home folder opens.
CACHE_VARIABLES = {
    "npm_config_cache": "npm", "YARN_CACHE_FOLDER": "yarn", "npm_config_store_dir": "pnpm",
    "BUN_INSTALL_CACHE_DIR": "bun", "PIP_CACHE_DIR": "pip", "UV_CACHE_DIR": "uv",
    "POETRY_CACHE_DIR": "poetry", "XDG_CACHE_HOME": "xdg", "GOCACHE": "go-build",
    "GOMODCACHE": "go-mod", "CARGO_HOME": "cargo", "GRADLE_USER_HOME": "gradle",
    "DENO_DIR": "deno", "COMPOSER_CACHE_DIR": "composer",
}


def isolated_cache_dir(workspace: Path) -> Path:
    import hashlib

    real = os.path.realpath(workspace)
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "quark-sandbox" / hashlib.sha256(real.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def isolated_env(env: dict[str, str], cache: Path | None = None) -> dict[str, str]:
    kept = {key: value for key, value in env.items() if not ISOLATED_ENV_DROP.search(key)}
    if cache is not None:
        for key, folder in CACHE_VARIABLES.items():
            kept[key] = str(cache / folder)
        kept["npm_config_update_notifier"] = "false"
    return kept
from .netfilter import DOMAINS_UNAVAILABLE_ERROR, DomainProxy, describe as describe_domains, is_supported, normalize_domains
from .sandbox import (
    NETWORK_UNAVAILABLE_ERROR,
    SANDBOX_UNAVAILABLE_WARNING,
    WINDOWS_NETWORK_ERROR,
    find_sandbox,
    sandbox_argv,
)
from . import winusers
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
    # Set by the agent for each turn: in Momentum, sandboxed commands run without asking.
    auto_isolated = False
    refused_log: list | None = None  # where Momentum keeps the commands refused that way
    # The network of those commands ("momentum": {"network": ...}): package registries and code
    # hosts by default, so a command nobody approved can't send what it reads anywhere else.
    isolated_network: str | list = ISOLATED_NETWORK
    # A side agent's copy of a Momentum turn's shell: agent.step leaves its limits as they are.
    isolation_pinned: bool = False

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
        allow_paths: list[str] | None = None,
    ):
        self.workspace = workspace
        # Paths outside the workspace the user opened in their own settings
        # (--shell-allow-path): writable for every sandboxed command, without asking.
        self.allow_paths = list(allow_paths or [])
        # Asks about one path a command wants to write to (pathgrants.py): (question, detail).
        # Front ends replace it, as they replace confirm, so it shows on their own approval card.
        self.path_approver = _ask_path_on_terminal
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
        if sandbox and sandbox[0] == "windows" and (not self.network or self.allow_domains) and not winusers.configured():
            self.description += " Commands are refused: the network can't be cut on Windows."
        elif sandbox:
            self.description += " Sandboxed: can write only inside the workspace."
            if not self.network:
                self.description += " No network access."
            elif self.allow_domains:
                self.description += describe_domains(self.allow_domains)
            if sandbox[0] in ("bwrap", "seatbelt", "windows"):
                self.description += (
                    " If a command must write outside the workspace (a cache, a folder next to the "
                    "project), name that path in write_paths: the user approves that one path for that "
                    "one command. Credentials, Quark's own folder and system folders are never opened."
                )
                self.parameters = {
                    **self.parameters,
                    "properties": {
                        **self.parameters["properties"],
                        "write_paths": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Paths outside the workspace this command must write to (each needs the user's approval).",
                        },
                    },
                }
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
        if sandbox is not None and sandbox[0] == "windows" and not winusers.configured():
            return WINDOWS_NETWORK_ERROR
        return NETWORK_UNAVAILABLE_ERROR if not self._network_now() else DOMAINS_UNAVAILABLE_ERROR

    def network_filter(self):
        """A context that runs the domain proxy for one command (see netfilter.py), giving
        the proxy, or None when the network isn't limited to some domains."""
        domains = self._domains_now()
        if not domains or not is_supported(find_sandbox()):
            return nullcontext(None)
        return DomainProxy(domains)

    def _argv(
        self, command: str, proxy: DomainProxy | None = None, grants: list | None = None
    ) -> tuple[list[str] | str, bool] | None:
        """The Popen target for `command`, and whether it needs shell=True. None
        when the network must be cut, or limited to some domains, but there's no
        sandbox to enforce it (or, for a domain list, no running proxy)."""
        if self._sandbox_now():
            sandbox = find_sandbox()
            if self._domains_now() and (proxy is None or not is_supported(sandbox)):
                return None
            if sandbox is not None and sandbox[0] == "windows":
                if not self._network_now():
                    network = "off"
                elif proxy is not None:
                    network = f"proxy:{proxy.port}"
                else:
                    network = "on"
                if network != "on" and not winusers.configured():
                    return None  # only writes can be confined without `quark sandbox setup`
                shell = self.windows_shell or find_windows_shell()
                paths = [str(grant.path) for grant in grants or []]
                extra = {"network": network} if network != "on" else {}
                return launcher_argv(self.workspace, shell.argv(command), *([paths] if paths else []), **extra), False
            if sandbox is not None:
                extra = {"proxy": proxy} if proxy is not None else {}
                if grants:
                    extra["grants"] = grants
                return sandbox_argv(sandbox, command, self.workspace, network=self._network_now(), **extra), False
            if not self._network_now():
                return None
            if not self._warned_sandbox_unavailable:
                print(SANDBOX_UNAVAILABLE_WARNING, file=sys.stderr)
                self._warned_sandbox_unavailable = True
        if self.windows_shell is not None:
            argv = self.windows_shell.argv(command)
            return argv, isinstance(argv, str)
        return command, True

    def _sandbox_now(self) -> bool:
        """Whether this command runs sandboxed: always with --shell-sandbox, and in Momentum for
        a command approved because it runs isolated (see run)."""
        return self.sandbox or bool(getattr(_isolated_state, "on", False))

    def _network_now(self) -> bool:
        override = getattr(_isolated_state, "network", None) if getattr(_isolated_state, "on", False) else None
        return self.network if override is None else override

    def _domains_now(self) -> list[str]:
        override = getattr(_isolated_state, "domains", None) if getattr(_isolated_state, "on", False) else None
        return self.allow_domains if override is None else override

    def _isolated_limits(self) -> tuple[bool, list[str]]:
        """(network, domains) for a command Momentum runs without asking: the user's own limit
        (--shell-network off, --shell-allow-domain) when there's one, else isolated_network. A
        domain list the sandbox here can't enforce becomes no network."""
        if not self.network or self.allow_domains:
            return self.network, self.allow_domains
        wanted = self.isolated_network
        if wanted == "on":
            return True, []
        if wanted == "off" or not wanted:
            return False, []
        try:
            domains = normalize_domains(wanted)
        except ValueError:
            domains = normalize_domains(ISOLATED_NETWORK)
        if not is_supported(find_sandbox()):
            return False, []
        return True, domains

    def can_isolate(self) -> bool:
        """A sandbox is there to run a command in that confines writes to the workspace, hides
        credentials and limits the network as _isolated_limits says. The Windows sandbox does
        the last two only with the accounts of `quark sandbox setup`."""
        sandbox = find_sandbox()
        if sandbox is None:
            return False
        if sandbox[0] == "windows":
            return winusers.configured()
        return True

    @property
    def confines_writes(self) -> bool:
        """Whether commands run in a sandbox that confines writes (so write_paths means something)."""
        return self._sandbox_now() and find_sandbox() is not None

    def trusted_grants(self) -> list:
        """Grants for the paths the user opened in their settings (--shell-allow-path). Ones
        that can't be opened (credentials, Quark's folder…) are skipped with a warning."""
        if not self.allow_paths or not self.confines_writes:
            return []
        grants, refused = pathgrants.check_requests(self.allow_paths, self.workspace, trusted=True)
        for reason in refused:
            print(f"Warning: --shell-allow-path: {reason}; not opened.", file=sys.stderr)
        return grants

    def _ask_path(self, grant, command: str) -> bool:
        """The user's answer for one path. Asked with no permission rule attached: a rule made
        from this card would allow the command, not the path."""
        saved_call = getattr(_rules_state, "call", None)
        _rules_state.call = None
        try:
            return bool(timed_ask(self.path_approver, grant.question, grant.describe(command)))
        finally:
            _rules_state.call = saved_call

    def run(self, command: str, timeout: int | None = None, write_paths: list[str] | None = None) -> str:
        timeout = int(timeout or DEFAULT_TIMEOUT)
        grants: list = []
        if write_paths and self.confines_writes:
            grants, refused = pathgrants.check_requests(write_paths, self.workspace)
            if refused:
                return (
                    "Error: command not run: write_paths can't open " + "; ".join(refused) + ". Nothing was "
                    "asked. Run it without those paths, or write inside the workspace instead."
                )
        # Momentum (unless "momentum": {"approve_sandboxed": false}): a command that runs in the
        # sandbox, writing only inside the workspace, goes ahead without asking; one that would
        # reach outside it (extra paths to write, or no sandbox on this computer) is refused
        # without asking, and the model is told to find another way. A permission rule the user
        # saved, or --shell-mode auto, still lets a command run as before.
        isolated = False
        if self.auto_isolated and not getattr(_rules_state, "allowed", False) and self.confirm is not approve_all:
            if write_paths or not self.can_isolate():
                if self.refused_log is not None:
                    self.refused_log.append(command)
                why = (
                    "it writes outside the workspace" if write_paths
                    else "this computer has no sandbox to run it in (`quark sandbox status`)"
                )
                return (
                    f"Error: command not run: in Momentum only commands that run in the sandbox, writing "
                    f"inside the workspace, run without the user; {why}. Nobody was asked. Find another "
                    "way inside the workspace, or leave that step for the user and say so in your summary."
                )
            isolated = True
        if not isolated and not self.ask(command):
            return f"Error: command rejected by user: {command}"
        for grant in grants:
            if is_cancelled():
                break
            if not self._ask_path(grant, command):
                return (
                    f"Error: command not run: the user did not allow writing to {grant.path}. "
                    "Don't ask for it again; work inside the workspace or ask the user."
                )

        if is_cancelled():
            return "Error: command not run: stopped by the user"

        _isolated_state.on = isolated
        _isolated_state.cache = None
        if isolated:
            _isolated_state.network, _isolated_state.domains = self._isolated_limits()
            cache = self._cache_grant()
            if cache is not None:
                grants = [*grants, cache]
                _isolated_state.cache = cache.path
        try:
            grants = self.trusted_grants() + grants
            with self.network_filter() as proxy:
                return self._run(command, timeout, proxy, grants)
        finally:
            _isolated_state.on = False
            _isolated_state.cache = None

    def _cache_grant(self):
        """The workspace's own package cache, opened for writing to this command (bubblewrap and
        Seatbelt; on Windows the sandbox already has a home folder of its own per workspace)."""
        sandbox = find_sandbox()
        if sandbox is None or sandbox[0] not in ("bwrap", "seatbelt"):
            return None
        path = isolated_cache_dir(self.workspace)
        try:
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            real = Path(os.path.realpath(path))
            info = os.lstat(real)
        except OSError:
            return None
        if not os.path.isdir(real) or real == Path(os.path.realpath(self.workspace)):
            return None
        return pathgrants.PathGrant(requested=str(path), path=real, identity=(info.st_dev, info.st_ino))

    def _run(self, command: str, timeout: int, proxy: DomainProxy | None, grants: list | None = None) -> str:
        grants = grants or []
        sandbox = find_sandbox() if self._sandbox_now() else None
        try:
            pathgrants.pin(grants, keep_fds=bool(sandbox and sandbox[0] == "bwrap"))
        except (pathgrants.PathChanged, OSError) as exc:
            pathgrants.release(grants)
            return f"Error: command not run: an approved path changed before it ran ({exc}). Nothing was run."
        try:
            return self._run_pinned(command, timeout, proxy, grants)
        finally:
            # A command can change any file: forget what it changed, so the model reads that again
            # before editing it. A file it left alone (a test run, a grep) stays known. An edit also
            # checks the file's bytes, so a later change by something still running is caught too.
            self.evidence.forget_changed()
            pathgrants.release(grants)

    def _run_pinned(self, command: str, timeout: int, proxy: DomainProxy | None, grants: list) -> str:
        target = self._argv(command, proxy, grants)
        if target is None:
            return self.unavailable_error
        argv, use_shell = target
        fds = [fd for grant in grants for fd in grant.fds]

        # What git would run later, outside the sandbox, because of this command (gitguard.py).
        git_before = None
        if self._sandbox_now() and find_sandbox():
            from . import gitguard

            git_before = gitguard.snapshot(self.workspace)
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
            env=(
                isolated_env(subprocess_env(), getattr(_isolated_state, "cache", None))
                if getattr(_isolated_state, "on", False) else subprocess_env()
            ),
            **({"pass_fds": fds} if fds else {}),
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
        if git_before is not None and sys.platform == "darwin":
            # As bwrap's own process namespace does on Linux and the job object on Windows: what
            # the command left running in the background ends with it, so it can't change git's
            # files after the check below. (A process that made itself a new session escapes;
            # the Seatbelt rules still hold for it.)
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
        if git_before is not None:
            from . import gitguard

            guarded = gitguard.check(self.workspace, git_before)
            if guarded:
                output += ("\n" if output else "") + guarded
        note = proxy.blocked_note() if proxy is not None else ""
        if note:
            output += ("\n" if output else "") + note
        if failure:
            return f"Error: command {failure}" + (f"\n{output.strip()}" if output.strip() else "")
        can_grant = "write_paths" in self.parameters["properties"]
        hint = ""
        if process.returncode and self._sandbox_now() and find_sandbox():
            hint = signing_hint(output)
        if not hint and process.returncode and self.confines_writes:
            hint = pathgrants.blocked_hint(output, can_grant=can_grant)
        if not hint and self._sandbox_now() and (find_sandbox() or ("",))[0] == "bwrap":
            hint = pathgrants.private_tmp_hint(command, output, self.workspace, grants, can_grant,
                                                  failed=bool(process.returncode))
        if hint:
            output += ("\n" if output else "") + hint
        output += f"\n[exit code {process.returncode}]"
        return output.strip()


# What git says when it can't sign a commit: the key (~/.ssh, ~/.gnupg) is hidden in the sandbox.
_SIGNING_FAILED = re.compile(
    r"gpg failed to sign|failed to sign the data|couldn't load public key|ssh-keygen.*(sign|key)|"
    r"cannot exec .*(sign|gpg)|error: (?:gpg|ssh) .*sign",
    re.IGNORECASE,
)


def signing_hint(output: str) -> str:
    """A hint when a commit failed because git couldn't sign it inside the sandbox."""
    unsigned = "failed to write commit object" in output and re.search(r"sign|gpg|ssh|key", output, re.I)
    if not unsigned and not _SIGNING_FAILED.search(output):
        return ""
    return (
        "[sandbox: git couldn't sign the commit. This user's git signs commits with a key that the "
        "sandbox hides (~/.ssh, ~/.gnupg), so signed commits can't be made from here. Don't turn "
        "signing off: leave the changes staged and tell the user to commit them from a terminal.]"
    )


def _ask_path_on_terminal(question: str, detail: str) -> bool:
    """The path approval when no front end took it over: on a terminal, ask; otherwise refuse
    (there's nobody to ask, and a path is never opened without a yes)."""
    from ..i18n import is_yes, tr, yes_no

    if not sys.stdin.isatty():
        print(f"{tr(question)}\n{detail}\n{tr('No terminal to approve it; refused.')}", file=sys.stderr)
        return False
    return is_yes(input(f"{tr(question)}\n{detail}\n{yes_no()} "))
