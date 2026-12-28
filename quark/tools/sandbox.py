"""Optional confinement for run_shell: bubblewrap (bwrap) on Linux, Seatbelt
(sandbox-exec) on macOS, a write-restricted token on Windows (winsandbox.py).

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

On Windows only writes are confined (see winsandbox.py): without administrator rights
nothing can cut or filter one command's network, so a network cut or a domain list is
refused there.

Without a sandbox (Linux without bwrap) and with the network on, run_shell warns once
and runs unsandboxed, same as before this existed."""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .netfilter import DomainProxy
    from .pathgrants import PathGrant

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
WINDOWS_NETWORK_ERROR = (
    "Error: command not run: the network is cut for run_shell (--shell-network off, or limited "
    "with --shell-allow-domain), but Windows' default sandbox can only confine file writes. "
    "Run `quark sandbox setup` once (it asks for administrator rights) so that commands run as "
    "an account of their own whose network can be cut or filtered, or allow the network with "
    "--shell-network on, or run Quark in WSL."
)


def bwrap_path() -> str | None:
    return shutil.which("bwrap")


def sandbox_exec_path() -> str | None:
    if sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC):
        return SANDBOX_EXEC
    return None


def find_sandbox() -> tuple[str, str] | None:
    """The sandbox available on this machine, as (kind, executable): kind is
    "bwrap", "seatbelt" or "windows" (whose executable is the Python, or quark.exe, that
    runs winsandbox.main). None when there isn't one."""
    if sys.platform == "darwin":
        sandbox_exec = sandbox_exec_path()
        return ("seatbelt", sandbox_exec) if sandbox_exec else None
    if sys.platform.startswith("linux"):
        bwrap = bwrap_path()
        return ("bwrap", bwrap) if bwrap else None
    if sys.platform == "win32":
        return ("windows", sys.executable)
    return None


# Credentials in the home folder a command has no business reading: hidden inside the sandbox
# (an empty folder in their place), since with the network on it could send them anywhere.
# One that contains the workspace is left alone, or the workspace itself would disappear.
SECRET_DIRS = (
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".quark", ".config/gh", ".config/gcloud",
    # Browsers (cookies, saved passwords), keyrings and password managers, other tools' logins.
    ".mozilla", ".config/google-chrome", ".config/chromium", ".config/BraveSoftware",
    ".config/microsoft-edge", ".config/vivaldi", ".local/share/keyrings", ".password-store",
    ".config/op", ".config/hub", ".config/rclone", ".terraform.d", ".config/doctl", ".oci",
    ".config/Bitwarden", ".config/keepassxc",
    "Library/Keychains", "Library/Cookies", "Library/Application Support/Google/Chrome",
    "Library/Application Support/Firefox", "Library/Application Support/BraveSoftware",
)
SECRET_FILES = (
    ".netrc", ".git-credentials", ".pypirc", ".npmrc", ".vault-token", ".cargo/credentials",
    ".cargo/credentials.toml", ".config/git/credentials", ".bash_history", ".zsh_history",
    ".python_history", ".psql_history", ".mysql_history",
)
# Anything else directly in the home folder whose name says it holds keys (~/.android-keys,
# ~/secrets, ~/tokens.txt): hidden too.
SECRET_WORDS = re.compile(r"key|secret|credential|token|passw|vault|\.jks$|\.keystore$|\.pem$|\.p12$|\.pfx$", re.IGNORECASE)
# Inside the workspace's .git, what git runs later, outside the sandbox (hooks, and config
# settings such as core.hooksPath or core.fsmonitor): read-only, so a sandboxed command can't
# plant something that runs unsandboxed at the user's next commit. Commits still work.
GIT_PROTECTED = ("hooks", "config")


def _secret_paths(workspace: Path, home: Path | None = None) -> tuple[list[Path], list[Path]]:
    home = home or Path.home()
    resolved = Path(os.path.realpath(workspace))

    def keep(path: Path) -> bool:
        real = Path(os.path.realpath(path))
        return real.exists() and real != resolved and real not in resolved.parents

    dirs = [home / name for name in SECRET_DIRS if keep(home / name) and (home / name).is_dir()]
    files = [home / name for name in SECRET_FILES if keep(home / name) and (home / name).is_file()]
    try:
        named = sorted(home.iterdir())
    except OSError:
        named = []
    for path in named:
        if not SECRET_WORDS.search(path.name) or path in dirs or path in files or not keep(path):
            continue
        if path.is_dir():
            dirs.append(path)
        elif path.is_file():
            files.append(path)
    # A secret folder that contains the workspace (a background task's worktree lives in
    # ~/.quark/tasks/…) can't be hidden whole, or the workspace would go too: everything in it
    # beside the way down to the workspace is hidden instead (keys, the web token, other tasks).
    for name in SECRET_DIRS:
        folder = Path(os.path.realpath(home / name))
        if folder.is_dir() and folder in resolved.parents:
            _hide_beside(folder, resolved, dirs, files)
    return dirs, files


def _hide_beside(folder: Path, workspace: Path, dirs: list[Path], files: list[Path]) -> None:
    current = folder
    while current != workspace:
        try:
            children = list(current.iterdir())
        except OSError:
            return
        step = None
        for child in children:
            if child == workspace or child in workspace.parents:
                step = child
            elif child.is_dir():
                dirs.append(child)
            elif child.exists():
                files.append(child)
        if step is None:
            return
        current = step


def _git_protected(workspace: Path) -> list[Path]:
    """Read-only inside the sandbox: `.git` when it is a file (a linked worktree's or a
    submodule's, naming the folder git reads), and in every git folder of the project (its own,
    its linked worktrees', its submodules') the config, the hooks and the files that make git read
    its config from elsewhere. Files that don't exist yet are gitguard.py's job."""
    from .gitguard import REDIRECTS, _git_folders, linked_git_files

    git = Path(workspace) / ".git"
    if git.is_symlink():
        return []  # the link itself is put back by gitguard.check; its target is outside or inside
    if git.is_file():
        return [git]
    if not git.is_dir():
        return []
    return [
        folder / name
        for folder in _git_folders(git)
        for name in (*GIT_PROTECTED, *REDIRECTS)
        if (folder / name).exists()
    ] + linked_git_files(workspace)


def build_sandboxed_argv(
    bwrap: str,
    command: str,
    workspace: Path,
    network: bool = True,
    proxy: "DomainProxy | None" = None,
    grants: "list[PathGrant] | None" = None,
) -> list[str]:
    """The argv to run `command` (via `sh -c`) inside a bubblewrap sandbox rooted
    at the real filesystem, read-only, with `workspace` the one writable path.
    With network=False the command also gets its own empty network namespace.
    With a domain proxy (and the network on) it gets an empty namespace too, whose
    only way out is that proxy (see netfilter.py)."""
    root = str(workspace)
    argv = [
        bwrap,
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
        "--bind", root, root,
    ]
    # Paths the user approved for this command (pathgrants.py): the descriptor opened when it
    # was checked, so the mount is that very folder even if a link replaced its name since.
    for grant in grants or []:
        if grant.fds:
            argv += ["--bind-fd", str(grant.fds[-1]), str(grant.path)]
        else:
            argv += ["--bind", str(grant.path), str(grant.path)]
    git = Path(workspace) / ".git"
    if git.is_dir() and not git.is_symlink():
        # .git bound onto itself: a mount point can't be renamed or deleted (EBUSY), so a
        # command can't move it away and put a copy with its own config in its place.
        argv += ["--bind", str(git), str(git)]
    for path in _git_protected(workspace):
        argv += ["--ro-bind", str(path), str(path)]
    dirs, files = _secret_paths(workspace)
    for path in dirs:
        argv += ["--tmpfs", str(path)]
    for path in files:
        argv += ["--ro-bind", "/dev/null", str(path)]
    argv += [
        "--chdir", root,
        "--unshare-pid",
    ]
    inner = ["sh", "-c", command]
    if not network:
        argv.append("--unshare-net")
    elif proxy is not None:
        from .netfilter import bwrap_filter_args

        filtered = bwrap_filter_args(proxy, command)
        if filtered is None:
            raise RuntimeError("no Python interpreter to run the network filter's bridge")
        options, inner = filtered
        argv += options
    argv += ["--die-with-parent", *inner]
    return argv


def seatbelt_profile(
    network: bool = True,
    hidden: list[Path] | None = None,
    read_only: list[Path] | None = None,
    proxy: "DomainProxy | None" = None,
    grants: "list[PathGrant] | None" = None,
    workspace: Path | None = None,
) -> str:
    """The Seatbelt (SBPL) profile: everything allowed except file writes outside
    the WORKSPACE/TMPDIR parameters, temp dirs and /dev, and optionally network. `hidden`
    paths can't be read either; `read_only` ones (inside the workspace) can't be written."""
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
    def quoted(path: Path) -> str:
        return '"' + os.path.realpath(path).replace("\\", "\\\\").replace('"', '\\"') + '"'

    for grant in grants or []:
        # The path as approved, already real: resolving it again here would follow a link
        # put in its place since (pathgrants.pin checked it just before).
        kind = "subpath" if grant.is_dir else "literal"
        text = str(grant.path).replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'(allow file-write* ({kind} "{text}"))')
    for path in read_only or []:
        lines.append(f"(deny file-write* (subpath {quoted(path)}))")
    if workspace is not None:
        lines += _seatbelt_git_rules(workspace)
    for path in hidden or []:
        lines.append(f"(deny file-read* file-write* (subpath {quoted(path)}))")
    if not network:
        lines.append("(deny network*)")
    elif proxy is not None:
        from .netfilter import seatbelt_filter_rules

        lines += seatbelt_filter_rules(proxy)
    return "\n".join(lines) + "\n"


def _seatbelt_git_rules(workspace: Path) -> list[str]:
    """`.git` itself can't be created, renamed, replaced or deleted, and nowhere inside it can a
    command write the config, the hooks or the files that make git read its config from
    elsewhere, whether they exist yet or not (in submodules' and linked worktrees' folders too).
    No `.git` can be written anywhere in the project either, so on macOS a command can't make a
    repository or add a submodule. macOS ignores case, so the patterns do too. Unlike Linux and
    Windows, a process a command leaves behind keeps running, so this can't wait for
    gitguard.check after the command."""
    def escape(c: str) -> str:
        return "\\" + c if c in ".^$*+?()[]{}|\\" else ('\\"' if c == '"' else c)

    def nocase(text: str) -> str:
        return "".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else escape(c) for c in text)

    root = "".join(escape(c) for c in os.path.realpath(workspace))
    git = root + "/" + nocase(".git")
    names = "|".join(nocase(n) for n in ("config", "config.worktree", "commondir", "hooks"))
    folder = f"{git}(/{nocase('modules')}/.+|/{nocase('worktrees')}/[^/]+)?"
    dot_git = nocase(".git")
    return [
        # .git itself, and any .git anywhere in the project: no new repository, submodule
        # checkout or .git file pointing git at a copy with its own config.
        f'(deny file-write* (regex #"^{root}/(.*/)?{dot_git}$"))',
        # The folders that hold submodules' and worktrees' git folders can't be moved or
        # replaced (by a link to a copy outside .git, which these rules wouldn't cover).
        f'(deny file-write* (regex #"^{git}/({nocase("modules")}|{nocase("worktrees")})$"))',
        f'(deny file-write* (regex #"^{folder}/({names})(/.*)?$"))',
    ]


def build_seatbelt_argv(
    sandbox_exec: str,
    command: str,
    workspace: Path,
    network: bool = True,
    proxy: "DomainProxy | None" = None,
    grants: "list[PathGrant] | None" = None,
) -> list[str]:
    """The argv to run `command` (via `sh -c`) under sandbox-exec with
    seatbelt_profile(). Seatbelt matches real paths (/var is /private/var), so
    the workspace and temp dir are passed resolved."""
    dirs, files = _secret_paths(workspace)
    filtered = network and proxy is not None
    if filtered:
        from .netfilter import seatbelt_env_prefix

        env_prefix = seatbelt_env_prefix(proxy)
    else:
        env_prefix = []
    return [
        sandbox_exec,
        "-p", seatbelt_profile(
            network, hidden=[*dirs, *files], read_only=_git_protected(workspace), proxy=proxy if filtered else None, workspace=workspace,
            grants=grants,
        ),
        "-D", f"WORKSPACE={os.path.realpath(workspace)}",
        "-D", f"TMPDIR={os.path.realpath(tempfile.gettempdir())}",
        *env_prefix,
        "sh", "-c", command,
    ]


def sandbox_argv(
    sandbox: tuple[str, str],
    command: str,
    workspace: Path,
    network: bool = True,
    proxy: "DomainProxy | None" = None,
    grants: "list[PathGrant] | None" = None,
) -> list[str]:
    kind, executable = sandbox
    if kind == "windows":
        # The caller passes what the Windows shell runs; see RunShellTool._argv.
        raise ValueError("the Windows sandbox is built by winsandbox.launcher_argv")
    if kind == "seatbelt":
        return build_seatbelt_argv(executable, command, workspace, network, proxy=proxy, grants=grants)
    return build_sandboxed_argv(executable, command, workspace, network, proxy=proxy, grants=grants)
