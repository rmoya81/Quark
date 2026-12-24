"""Opening one path outside the workspace for one sandboxed command (run_shell's write_paths).

The sandbox lets a command write only inside the workspace (and its temp folder). Some
commands need one more place: a package manager's cache, a build output folder next to the
project, a tool's settings. Instead of switching the sandbox off for them, the model names
that path in `write_paths`, the user approves that exact path, and the command runs with it
writable and everything else as closed as before.

The path goes through three steps:

1. **check_request**, before anyone is asked: the path is made absolute (relative ones are
   taken from the workspace), symlinks and `..` are resolved, and what the user is shown is
   the real path it ends at. Some paths are never offered: the root of a drive, the home
   folder itself or anything above the workspace, credentials (~/.ssh, ~/.aws, …) and Quark's
   own folder (~/.quark, with its keys, hooks and plugins), places whose contents run later
   outside the sandbox (~/.bashrc, ~/.local/bin, autostart and launch agents, git's own
   config, Python's user packages, editors' plugins, build tools' init scripts, another
   repository or its .git), the code Quark itself runs from, and system folders.
2. **Approval**, a question of its own for each path ("Let this command write to …?"), so
   "always" in a front end means that path for the conversation, never any path.
3. **pin**, right before the command starts: the path is resolved again and must still be
   the approved one, the very same folder or file (device and inode), with no symlink
   anywhere along it. On Linux it is opened component by component without following links
   and the open descriptor itself is bound into bubblewrap (`--bind-fd`), so swapping a
   folder for a symlink after that changes nothing. On macOS Seatbelt matches real paths,
   so the rule can't be redirected by a link. On Windows the launcher opens the folder
   without delete sharing (so it can't be moved away while the command runs), checks
   Windows' own final name for it, and labels it for the sandbox only for that command.

What a grant doesn't do: reading was never limited (except the hidden credentials, which
stay hidden and can't be granted), and the network rules don't change.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import stat
import sys
import sysconfig
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .sandbox import SECRET_DIRS, SECRET_FILES

PATH_QUESTION = "Let this command write to {path}?"
MAX_GRANTS = 8

# Under the home folder: places whose contents something runs later, outside the sandbox.
RUNS_LATER = (
    ".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".profile", ".zshrc", ".zshenv",
    ".zprofile", ".zlogin", ".cshrc", ".tcshrc", ".kshrc", ".inputrc", ".xprofile", ".xinitrc",
    ".xsession", ".pam_environment", ".gitconfig", ".config/git", ".local/bin", "bin",
    ".config/autostart", ".config/systemd", ".config/fish", ".config/environment.d",
    ".config/nushell", ".config/powershell", "Library/LaunchAgents", "Library/LaunchDaemons",
    "Documents/PowerShell", "Documents/WindowsPowerShell",
    "AppData/Roaming/Microsoft/Windows/Start Menu",
    ".cargo/bin", "go/bin", ".deno/bin", ".bun/bin", ".npm-global/bin", ".pyenv/shims",
    ".local/share/applications", ".vscode", ".cursor", ".claude", ".codex", ".agents", ".config/opencode", ".pi",
    # Code or settings that other programs load when they start: Python's user packages (a .pth
    # file there runs in every Python), editors' plugins and init files, build tools' init
    # scripts and the settings that pick a compiler wrapper or a package index.
    ".local/lib", "Library/Python", "AppData/Roaming/Python", ".ipython", ".jupyter",
    ".vim", ".config/nvim", ".local/share/nvim", ".emacs.d", ".config/emacs", ".config/Code", ".config/Cursor",
    "AppData/Roaming/Code", "Library/Application Support/Code", ".gradle/init.d", ".gradle/init.gradle",
    ".gradle/init.gradle.kts", ".gradle/gradle.properties", ".m2/settings.xml", ".cargo/config",
    ".cargo/config.toml", ".config/pip", ".pip", "AppData/Roaming/pip", ".config/direnv", ".config/tmux",
)
# Folders under the home folder that may hold anything: only a folder inside them can be granted.
HOME_CONTAINERS = (".cache", ".config", ".local", ".local/share", "AppData", "AppData/Roaming", "AppData/Local",
                   "AppData/LocalLow", "Library", "Library/Application Support", "Documents")
POSIX_SYSTEM = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/libx32", "/proc", "/sbin",
                "/sys", "/usr", "/var/lib", "/var/spool", "/var/run", "/run", "/System", "/Library",
                "/Applications", "/private/etc", "/private/var/db", "/root", "/snap", "/opt")


class GrantRefused(ValueError):
    """A path that can't be offered for writing; the message says why (for the model)."""


@dataclass
class PathGrant:
    requested: str
    path: Path  # real, absolute, no symlinks
    given: Path | None = None  # the request made absolute, before resolving: resolved again at pin
    create: bool = False  # doesn't exist yet: Quark makes it (a folder) once approved
    identity: tuple[int, int] | None = None  # (device, inode) when it was checked
    is_dir: bool = True
    fds: list[int] = field(default_factory=list)

    @property
    def question(self) -> str:
        return PATH_QUESTION.format(path=self.path)

    def describe(self, command: str) -> str:
        what = "a new folder, Quark creates it" if self.create else ("a folder" if self.is_dir else "a file")
        lines = [str(self.path) + f" ({what})"]
        if self.requested.strip() != str(self.path):
            lines.append(f"asked as: {self.requested.strip()}")
        lines.append(f"for: {command}")
        lines.append("Only for this command; everything else outside the project stays closed.")
        return "\n".join(lines)


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _norm(path: Path) -> str:
    text = str(path)
    return os.path.normcase(text) if os.name == "nt" else text


def _same(a: Path, b: Path) -> bool:
    return _norm(a) == _norm(b)


def _inside(path: Path, root: Path) -> bool:
    """path is root or below it (case-insensitively on Windows)."""
    p, r = _norm(path), _norm(root).rstrip("\\/")
    return p == r or p.startswith(r + os.sep) or (os.altsep is not None and p.startswith(r + os.altsep))


def _quark_code_dirs() -> list[Path]:
    """Where the Python and the Quark that run unsandboxed live: writable code there would
    run outside the sandbox the next time Quark starts."""
    dirs = {Path(__file__).resolve().parent.parent, Path(sys.prefix), Path(sys.base_prefix)}
    for key in ("purelib", "platlib", "stdlib", "scripts"):
        try:
            dirs.add(Path(sysconfig.get_path(key)))
        except (KeyError, TypeError):
            pass
    if getattr(sys, "frozen", False):
        dirs.add(Path(sys.executable).parent)
    return [_real(d) for d in dirs if str(d)]


def _windows_system() -> list[Path]:
    roots = []
    for name in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData"):
        value = os.environ.get(name)
        if value:
            roots.append(Path(value))
    return roots


def check_request(
    raw: str,
    workspace: Path,
    home: Path | None = None,
    config_dir: Path | None = None,
    trusted: bool = False,
) -> PathGrant:
    """The grant for one requested path, or GrantRefused saying why it can't be offered.
    trusted (paths the user listed in their own settings) skips the system-folder rule only."""
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise GrantRefused("an empty path")
    home = _real(home or Path.home())
    from ..config import CONFIG_DIR

    quark_dir = _real(config_dir or CONFIG_DIR)
    workspace = _real(workspace)
    given = Path(os.path.expanduser(raw.strip()))
    if not given.is_absolute():
        given = workspace / given
    real = _real(given)
    shown = f"{raw.strip()} (that is {real})" if str(real) != raw.strip() else str(real)

    if _inside(real, workspace):
        raise GrantRefused(f"{shown} is inside the project, which the command can already write to")
    if real.parent == real or (os.name == "nt" and len(real.parts) <= 1):
        raise GrantRefused(f"{shown} is the root of a drive")
    if _inside(workspace, real):
        raise GrantRefused(f"{shown} holds the project; only a folder outside it can be opened")
    if _inside(home, real):
        raise GrantRefused(f"{shown} is the home folder or above it; ask for a folder inside it")
    if _inside(real, quark_dir) or _inside(quark_dir, real):
        raise GrantRefused(f"{shown} is Quark's own folder (settings, keys, hooks, plugins)")
    for name in (*SECRET_DIRS, *SECRET_FILES):
        secret = _real(home / name)
        if _inside(real, secret) or _inside(secret, real):
            raise GrantRefused(f"{shown} holds credentials ({home / name})")
    lowered = {part.lower() for part in real.parts}
    for name in (".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".quark", ".password-store"):
        if name in lowered:
            raise GrantRefused(f"{shown} is inside a credentials folder ({name})")
    if ".git" in lowered:
        raise GrantRefused(f"{shown} is inside a git repository's own folder (.git): its hooks and config run at the next commit")
    if (real / ".git").exists():
        raise GrantRefused(
            f"{shown} is a git repository: what is in its .git runs at the next commit; ask for the folder inside it that the command writes to"
        )
    try:
        import site

        user_site = site.getusersitepackages()
    except (AttributeError, TypeError, ValueError):
        user_site = None
    if user_site and _inside(real, _real(Path(user_site))):
        raise GrantRefused(f"{shown}: Python loads what is there each time it starts ({user_site})")
    for name in RUNS_LATER:
        later = _real(home / name)
        if _inside(real, later) or _inside(later, real):
            raise GrantRefused(f"{shown}: what is there runs later, outside the sandbox ({home / name})")
    for name in HOME_CONTAINERS:
        if _same(real, _real(home / name)):
            raise GrantRefused(f"{shown} holds the settings of many programs; ask for one folder inside it")
    if _same(real.parent, home) and real.name.startswith(".") and not real.is_dir():
        raise GrantRefused(f"{shown} is a settings file in the home folder")
    for code in _quark_code_dirs():
        if _inside(real, code) or _inside(code, real):
            raise GrantRefused(f"{shown} holds the code Quark itself runs ({code})")
    if not trusted and not _inside(real, home):  # (the home may itself be under one: /root)
        system = _windows_system() if os.name == "nt" else [Path(p) for p in POSIX_SYSTEM]
        for root in system:
            if _inside(real, _real(root)) or _inside(_real(root), real):
                raise GrantRefused(f"{shown} is a system folder")
        if os.name == "nt":
            users = _real(home).parent
            if _same(real.parent, users) or _same(real, users):
                raise GrantRefused(f"{shown} is another user's folder")
        elif _inside(real, Path("/home")) and not _inside(real, home):
            raise GrantRefused(f"{shown} belongs to another user")

    try:
        info = os.stat(real)
    except FileNotFoundError:
        # A folder to create. Its nearest existing parent must be a folder.
        parent = real.parent
        while not parent.exists() and parent.parent != parent:
            parent = parent.parent
        if not parent.is_dir():
            raise GrantRefused(f"{shown}: {parent} isn't a folder") from None
        return PathGrant(raw, real, given=given, create=True)
    except OSError as exc:
        raise GrantRefused(f"{shown} can't be read: {exc.strerror or exc}") from None
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise GrantRefused(f"{shown} is neither a folder nor a file")
    return PathGrant(raw, real, given=given, identity=(info.st_dev, info.st_ino), is_dir=stat.S_ISDIR(info.st_mode))


def _unwrap(raws) -> list:
    """Small models often send the list as text ('["/tmp/x"]') or wrap one path in it
    ('[/tmp/x]') or a file URI. Takes the paths out; each is still checked and approved as it is."""
    if isinstance(raws, str):
        text = raws.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                raws = parsed
        if isinstance(raws, str):
            raws = [raws]
    paths = []
    for raw in list(raws or []):
        if isinstance(raw, str):
            raw = raw.strip()
            while len(raw) >= 2 and (raw[0], raw[-1]) in (("[", "]"), ('"', '"'), ("'", "'")):
                raw = raw[1:-1].strip()
            if raw.startswith("file://"):  # a file URI names a local path
                from urllib.parse import unquote, urlparse

                uri = urlparse(raw)
                if uri.netloc in ("", "localhost"):
                    raw = unquote(uri.path)
                    if os.name == "nt" and len(raw) > 2 and raw[0] == "/" and raw[2] == ":":
                        raw = raw[1:]  # file:///C:/x
        paths.append(raw)
    return paths


def check_requests(raws, workspace: Path, trusted: bool = False, **kwargs) -> tuple[list[PathGrant], list[str]]:
    """Grants for a list of requested paths, and the reasons for the ones refused."""
    raws = _unwrap(raws)
    grants: list[PathGrant] = []
    refused: list[str] = []
    for raw in list(raws or [])[: MAX_GRANTS + 1]:
        try:
            grant = check_request(raw, workspace, trusted=trusted, **kwargs)
        except GrantRefused as exc:
            refused.append(str(exc))
            continue
        if any(_inside(grant.path, g.path) for g in grants):
            continue
        grants = [g for g in grants if not _inside(g.path, grant.path)] + [grant]
    if len(raws or []) > MAX_GRANTS:
        refused.append(f"at most {MAX_GRANTS} paths per command")
    return grants, refused


class PathChanged(Exception):
    pass


def _walk_nofollow(path: Path) -> int:
    """An O_PATH (or read-only) descriptor for `path`, opened one component at a time
    without following any symlink. Raises PathChanged if one is a link, or missing."""
    o_path = getattr(os, "O_PATH", 0)
    flags_dir = (o_path or os.O_RDONLY) | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    fd = os.open("/", flags_dir | getattr(os, "O_DIRECTORY", 0))
    try:
        for part in path.parts[1:]:
            try:
                nxt = os.open(part, flags_dir, dir_fd=fd)
            except OSError as exc:
                raise PathChanged(f"{path}: {exc.strerror or exc} at {part}") from None
            os.close(fd)
            fd = nxt
            if stat.S_ISLNK(os.fstat(fd).st_mode):
                raise PathChanged(f"{path}: {part} is now a symbolic link")
        return fd
    except BaseException:
        os.close(fd)
        raise


def pin(grants: list[PathGrant], keep_fds: bool) -> None:
    """Checks, right before the command, that every grant is still the approved path: makes
    the folders still to create, resolves each path again (must be the same), and on POSIX
    walks it without following links and compares device and inode. With keep_fds the
    descriptors stay open in grant.fds (for bwrap's --bind-fd); release() closes them.
    Raises PathChanged when anything moved."""
    for grant in grants:
        if grant.create:
            try:
                os.makedirs(grant.path, exist_ok=True)
            except OSError as exc:
                raise PathChanged(f"{grant.path} could not be created: {exc.strerror or exc}") from None
            info = os.lstat(grant.path)
            if not stat.S_ISDIR(info.st_mode):
                raise PathChanged(f"{grant.path} is not a folder after creating it")
            grant.identity = (info.st_dev, info.st_ino)
            grant.create = False
        again = _real(grant.given or grant.path)
        if not _same(again, grant.path) or not _same(_real(grant.path), grant.path):
            raise PathChanged(f"{grant.requested} now leads to {again}, not to the approved {grant.path}")
        if os.name == "nt":
            info = os.stat(grant.path)
            if grant.identity and (info.st_dev, info.st_ino) != grant.identity:
                raise PathChanged(f"{grant.path} was replaced after it was approved")
            continue
        fd = _walk_nofollow(grant.path)
        info = os.fstat(fd)
        if grant.identity and (info.st_dev, info.st_ino) != grant.identity:
            os.close(fd)
            raise PathChanged(f"{grant.path} was replaced after it was approved")
        if keep_fds:
            grant.fds.append(fd)
        else:
            os.close(fd)


def release(grants: list[PathGrant]) -> None:
    for grant in grants:
        while grant.fds:
            try:
                os.close(grant.fds.pop())
            except OSError:
                pass


# What a command that hit the sandbox's walls usually prints.
BLOCKED_HINTS = ("Read-only file system", "Operation not permitted", "Access is denied", "EROFS", "EPERM")


def blocked_hint(output: str, can_grant: bool) -> str:
    """A line for the model when the output looks like a write blocked by the sandbox."""
    if not any(hint in output for hint in BLOCKED_HINTS):
        return ""
    if can_grant:
        return (
            "[sandbox: writes outside the project are blocked. If this command really must write to "
            "a path outside it, run it again with write_paths set to that folder; the user is asked "
            "to approve that one path.]"
        )
    return "[sandbox: writes outside the project are blocked.]"


# A path under /tmp in a command or its output: inside bubblewrap /tmp is an empty folder of the
# command's own, gone when it ends, so `/tmp/x/file` fails as missing and `/tmp/file` is lost.
_TMP_PATH = re.compile(r"(?<![\w.~/-])/tmp/[^\s'\";|&<>()`]+")


def private_tmp_hint(command: str, output: str, workspace: Path, grants: list, can_grant: bool,
                     failed: bool = True) -> str:
    """A line for the model when a sandboxed (bubblewrap) command used the real /tmp: say that it
    has a throwaway /tmp of its own, and how to reach the real one. Empty when the paths are in
    the project or in a folder approved for this command. After a command that worked, only its
    own text counts: tools print temporary paths of their own all the time."""
    # bubblewrap only, so POSIX paths, whatever the machine running the tests.
    opened = [PurePosixPath(Path(root).as_posix()) for root in (workspace, *(grant.path for grant in grants))]
    for raw in _TMP_PATH.findall(f"{command}\n{output}" if failed else command):
        path = PurePosixPath(posixpath.normpath(raw.rstrip(".,:")))
        if any(path == root or root in path.parents for root in opened):
            continue
        line = (f"[sandbox: the /tmp in {path} is not the real one. Commands get an empty /tmp of their own, "
                "thrown away when they end, so files there are missing and what is written there is lost.")
        if can_grant:
            line += (" To use a folder under the real /tmp, run the command again with write_paths "
                     "set to that folder; the user is asked to approve that one path.")
        return line + "]"
    return ""
