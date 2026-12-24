"""Keeps a sandboxed command from planting something that git runs later, outside the sandbox.

Git runs programs named in a repository's config (core.fsmonitor, core.hooksPath, filter and
diff drivers…) and its hooks at the user's next `git status` or commit, with no sandbox. The
sandboxes keep `.git/config` and the hooks read-only (sandbox.py, winsandbox.py) and `.git`
itself from being renamed or replaced. What a read-only bind can't cover is a file that doesn't
exist yet, so after each sandboxed command this module looks at what git would read from
elsewhere because of it:

- `commondir` and `config.worktree` made in `.git` (or a submodule's or worktree's folder in
  it): with them git reads its config from another place. Removed.
- `.git` made by the command where there was none (`git init`): settings that run programs and
  hooks other than git's samples are moved aside, the rest of the repository is kept.
- `.git` as a file or a link (a linked worktree, a submodule) changed by the command: put back.

The config and hooks of a repository that was already there are never touched here, so changes
the user makes to them from another terminal while a command runs stay as they are.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

# Files in a git folder that make git read its config from somewhere else.
REDIRECTS = ("commondir", "config.worktree")
# What `git init`, `git remote add`, `git branch -u` and `git config user.*` write: settings that
# never run a program. Anything else in a repository the command created is moved aside.
SAFE_KEYS = (
    "core.repositoryformatversion", "core.filemode", "core.bare", "core.logallrefupdates",
    "core.ignorecase", "core.precomposeunicode", "core.symlinks", "core.autocrlf", "core.eol",
    "core.safecrlf", "extensions.objectformat", "extensions.refstorage", "init.defaultbranch",
    "user.name", "user.email", "core.worktree",
)
SAFE_PATTERNS = (
    ("remote.", (".url", ".pushurl", ".fetch")), ("branch.", (".remote", ".merge", ".rebase")),
    ("submodule.", (".url", ".active")),
)
BLOCKED_SUFFIX = ".quark-blocked"


@dataclass
class GitState:
    kind: str  # "dir", "file", "link" or "none"
    identity: object = None  # the file's bytes or the link's target, to put back
    redirects: set[str] = field(default_factory=set)
    links: dict[str, bytes] = field(default_factory=dict)  # linked worktrees' and submodules' .git files
    # Real paths of the config files and hooks folders of every git folder git would use here
    # (the project's, its worktrees' and submodules', wherever their .git points), as they were.
    present: set[str] = field(default_factory=set)


def _git_folders(git: Path) -> list[Path]:
    """`.git` and the git folders inside it: linked worktrees' and submodules' (nested too)."""
    folders = [git]
    worktrees = git / "worktrees"
    if worktrees.is_dir() and not worktrees.is_symlink():
        folders += [p for p in worktrees.iterdir() if p.is_dir() and not p.is_symlink()]
    modules = git / "modules"
    if modules.is_dir() and not modules.is_symlink():
        # Any folder that has (or had) git's files, even one a command emptied of its HEAD.
        for directory, subdirs, names in os.walk(modules):
            subdirs[:] = [d for d in subdirs if d not in ("objects", "refs", "logs")]
            if {"HEAD", "config", "hooks", *REDIRECTS} & {*names, *subdirs}:
                folders.append(Path(directory))
    return folders


def linked_git_files(workspace: Path) -> list[Path]:
    """The `.git` files of the project's linked worktrees and submodules that live inside it.
    Each names the folder git reads for that checkout: pointed at a copy with its own config,
    git would run what that config names there, or in the project when it looks into its
    submodules."""
    workspace = Path(os.path.realpath(workspace))
    git = workspace / ".git"
    if not git.is_dir() or git.is_symlink():
        return []
    found: set[Path] = set()
    worktrees = git / "worktrees"
    if worktrees.is_dir():
        for folder in worktrees.iterdir():
            try:
                found.add(Path((folder / "gitdir").read_text(encoding="utf-8").strip()))
            except OSError:
                continue
    for folder in _git_folders(git)[1:]:
        try:
            text = (folder / "config").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            key, _, value = line.strip().partition("=")
            if key.strip().lower() == "worktree" and value.strip():
                found.add(Path(os.path.normpath(folder / value.strip())) / ".git")
    try:
        text = (workspace / ".gitmodules").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    for line in text.splitlines():
        key, _, value = line.strip().partition("=")
        if key.strip().lower() == "path" and value.strip():
            found.add(Path(os.path.normpath(workspace / value.strip())) / ".git")
    inside = []
    for path in sorted(found):
        path = Path(os.path.normpath(path))
        if path != git and workspace in path.parents and path.is_file() and not path.is_symlink():
            inside.append(path)
    return inside


def snapshot(workspace: Path) -> GitState:
    git = Path(workspace) / ".git"
    try:
        if git.is_symlink():
            return GitState("link", os.readlink(git))
        if git.is_file():
            return GitState("file", git.read_bytes())
        if not git.is_dir():
            return GitState("none")
        redirects = {
            str(folder / name) for folder in _git_folders(git) for name in REDIRECTS if (folder / name).exists()
        }
        links = {}
        for path in linked_git_files(workspace):
            try:
                links[str(path)] = path.read_bytes()
            except OSError:
                continue
        return GitState("dir", redirects=redirects, links=links, present=_present(workspace))
    except OSError:
        return GitState("none")


def check(workspace: Path, before: GitState) -> str:
    """Undoes what the command did that git would act on outside the sandbox (see the module's
    note) and says what, for the command's output; "" when there was nothing."""
    git = Path(workspace) / ".git"
    after = snapshot(workspace)
    notes: list[str] = []
    try:
        if before.kind in ("file", "link") and (after.kind, after.identity) != (before.kind, before.identity):
            _set_aside(git)
            if before.kind == "link":
                os.symlink(before.identity, git)
            else:
                git.write_bytes(before.identity)
            notes.append(".git was changed; Quark put it back")
        elif before.kind == "none" and after.kind in ("file", "link"):
            _set_aside(git, keep=True)
            notes.append(f".git (pointing elsewhere) was moved to .git{BLOCKED_SUFFIX}")
        elif after.kind == "dir":
            new = sorted(after.redirects - before.redirects)
            for path in new:
                _set_aside(Path(path), keep=True)
            if new:
                names = ", ".join(str(Path(p).relative_to(workspace)) for p in new)
                notes.append(f"{names} would make git read its settings from elsewhere; moved aside")
            if before.kind == "none":
                notes += _clean_new_repository(git)
        if before.kind == "dir" and after.kind == "dir":
            notes += _clean_new_git_folders(workspace, before)
        if before.kind == "dir":
            changed = []
            for name, content in before.links.items():
                path = Path(name)
                try:
                    same = path.is_file() and not path.is_symlink() and path.read_bytes() == content
                except OSError:
                    same = False
                if not same:
                    if path.exists() or path.is_symlink():
                        _set_aside(path, keep=True)
                    path.write_bytes(content)
                    changed.append(str(path.relative_to(Path(os.path.realpath(workspace)))))
            if changed:
                notes.append(f"{', '.join(changed)} was changed; Quark put it back")
    except OSError as exc:
        notes.append(f"couldn't check git's files after the command ({exc})")
    if not notes:
        return ""
    return (
        "[sandbox: " + "; ".join(notes) + ". Git runs what a repository's settings and hooks name "
        "outside the sandbox, so a command can't change them; the user can, from a terminal.]"
    )


def _gitlinks(workspace: Path) -> list[str]:
    """Paths of the submodules recorded in the index (gitlinks), which `git status` looks into
    even without a .gitmodules entry. Git only reads the index here: nothing is run."""
    git = shutil.which("git")
    if git is None:
        return []
    try:
        result = subprocess.run(
            [git, "-c", "core.fsmonitor=false", "--no-optional-locks", "ls-files", "-s", "-z"],
            cwd=workspace, capture_output=True, timeout=20, stdin=subprocess.DEVNULL,
            env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1"},
        )
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for item in result.stdout.decode("utf-8", "replace").split("\0"):
        info, _, path = item.partition("\t")
        if info.startswith("160000 ") and path:
            found.append(path)
    return found


def _used_git_folders(workspace: Path) -> set[Path]:
    """Real paths of every git folder git would use in this project: `.git` and the folders in
    it, and wherever each submodule's or linked worktree's `.git` points, links followed (a
    `.git/modules` swapped for a link, or a submodule's `.git` naming a folder outside `.git`)."""
    workspace = Path(os.path.realpath(workspace))
    git = workspace / ".git"
    folders = {Path(os.path.realpath(p)) for p in _git_folders(git)}
    candidates = {workspace / path for path in _gitlinks(workspace)}
    candidates |= {path.parent for path in linked_git_files(workspace)}
    try:
        text = (workspace / ".gitmodules").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    for line in text.splitlines():
        key, _, value = line.strip().partition("=")
        if key.strip().lower() == "path" and value.strip():
            candidates.add(workspace / value.strip())
    for checkout in candidates:
        dotgit = checkout / ".git"
        try:
            if dotgit.is_dir():
                folders.add(Path(os.path.realpath(dotgit)))
            elif dotgit.is_file():
                first = dotgit.read_text(encoding="utf-8", errors="replace").strip().splitlines()[0]
                if first.lower().startswith("gitdir:"):
                    target = Path(first.split(":", 1)[1].strip())
                    folders.add(Path(os.path.realpath(target if target.is_absolute() else checkout / target)))
        except (OSError, IndexError):
            continue
    return folders


def _present(workspace: Path) -> set[str]:
    present = set()
    for folder in _used_git_folders(workspace):
        for name in ("config", "hooks"):
            path = folder / name
            if path.exists() or path.is_symlink():
                present.add(os.path.realpath(path))
    return present


def _clean_new_git_folders(workspace: Path, before: GitState) -> list[str]:
    """A config or hooks folder that git now uses and that wasn't there before the command (a
    submodule it added, a `.git` it pointed at a folder of its own): cleaned like a new
    repository's. Ones that were there are left alone, as everywhere here."""
    notes: list[str] = []
    for folder in sorted(_used_git_folders(workspace)):
        config, hooks = folder / "config", folder / "hooks"
        new_config = (config.exists() or config.is_symlink()) and os.path.realpath(config) not in before.present
        new_hooks = (hooks.exists() or hooks.is_symlink()) and os.path.realpath(hooks) not in before.present
        if new_config or new_hooks:
            notes += _clean_folder(folder, Path(workspace), config=new_config, hooks=new_hooks)
    return notes


def _set_aside(path: Path, keep: bool = False) -> None:
    if not keep:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists() or path.is_symlink():
            path.unlink()
        return
    target = path.with_name(path.name + BLOCKED_SUFFIX)
    n = 1
    while target.exists() or target.is_symlink():
        n += 1
        target = path.with_name(f"{path.name}{BLOCKED_SUFFIX}{n}")
    os.replace(path, target)


def _safe_key(key: str) -> bool:
    if key in SAFE_KEYS:
        return True
    return any(key.startswith(prefix) and key.endswith(ends) for prefix, ends in SAFE_PATTERNS)


def _clean_new_repository(git: Path) -> list[str]:
    """A repository the command created: settings that could run a program, and hooks, go."""
    notes: list[str] = []
    for folder in _git_folders(git):
        notes += _clean_folder(folder, git.parent)
    return notes


def _shown(path: Path, base: Path) -> str:
    try:
        return str(path.relative_to(Path(os.path.realpath(base))))
    except ValueError:
        try:
            return str(path.relative_to(base))
        except ValueError:
            return str(path)


def _clean_folder(folder: Path, base: Path, config: bool = True, hooks: bool = True) -> list[str]:
    """Moves aside the hooks (other than git's samples) and the settings that can run programs
    of one git folder (only its config, or only its hooks, when told so)."""
    notes: list[str] = []
    if hooks:
        path = folder / "hooks"
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            _set_aside(path, keep=True)
            notes.append(f"{_shown(path, base)} moved aside")
        elif path.is_dir():
            planted = [p for p in path.iterdir() if not p.name.endswith(".sample")]
            if planted:
                aside = path.with_name("hooks" + BLOCKED_SUFFIX)
                aside.mkdir(exist_ok=True)
                for hook in planted:
                    os.replace(hook, aside / hook.name)
                notes.append(f"hooks in {_shown(folder, base)} moved to {aside.name}")
    if config:
        path = folder / "config"
        if path.is_symlink() or (path.exists() and not path.is_file()):
            _set_aside(path, keep=True)
            notes.append(f"{_shown(path, base)} moved aside")
        elif path.is_file():
            entries = _read_config(path)
            if entries is None or not all(_safe_key(key) for key, _ in entries):
                kept = [(key, value) for key, value in entries or [] if _safe_key(key)]
                _set_aside(path, keep=True)
                _write_config(path, kept)
                notes.append(
                    f"{_shown(path, base)} had settings that can run programs; "
                    f"kept the plain ones, the file as it was is {path.name}{BLOCKED_SUFFIX}"
                )
    return notes


def _read_config(path: Path) -> list[tuple[str, str]] | None:
    """(key, value) pairs of a git config file, read by git itself without its includes; None
    when git can't read it (then nothing of it is kept)."""
    git = shutil.which("git")
    if git is None:
        return None
    try:
        result = subprocess.run(
            [git, "config", "--file", str(path), "--no-includes", "--list", "-z"],
            capture_output=True, timeout=10, env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    entries = []
    for item in result.stdout.decode("utf-8", "replace").split("\0"):
        if item:
            key, _, value = item.partition("\n")
            entries.append((key, value))  # git gives section and name in lower case already
    return entries


def _write_config(path: Path, entries: list[tuple[str, str]]) -> None:
    path.write_text("", encoding="utf-8")
    git = shutil.which("git")
    if git is None:
        return
    for key, value in entries:
        subprocess.run([git, "config", "--file", str(path), "--add", key, value], capture_output=True, timeout=10)
