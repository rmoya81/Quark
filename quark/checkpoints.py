"""File checkpoints: what the workspace looked like before the agent changed it, so
/rewind and /undo can put the files back along with the conversation.

Snapshots live in a private "shadow" git repository under ~/.quark/checkpoints/,
one per workspace, whose work tree is the workspace itself. That works the same
inside and outside a git project and never touches the project's own repository,
index, branches or stash. The project's .gitignore files are honoured (they are in
the work tree), and a few heavy directories are always left out (see
DEFAULT_EXCLUDES).

The agent takes a snapshot right before it runs a response's tool calls when any of
them can change files (see Agent._checkpoint), and records the snapshot's id on that
assistant message (Message.checkpoint), plus one more when that turn ends
(Message.checkpoint_after, on its last message). Rewinding the conversation to before
that message puts back the files the dropped turns changed, as they were in the first
snapshot, and leaves alone files changed some other way since (e.g. by hand): see
rewind_session().
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .session import Session, workspace_dir
from .message import said_by_user

CHECKPOINTS_DIR = Path.home() / ".quark" / "checkpoints"

# A workspace with more files than this (after .gitignore and DEFAULT_EXCLUDES) isn't
# snapshotted: copying it on every turn would be slow and fill the disk.
MAX_FILES = 20_000
# Files bigger than this are left out of snapshots (and so are never restored).
MAX_FILE_BYTES = 10 * 1024 * 1024

DEFAULT_EXCLUDES = (
    ".git/",
    "node_modules/",
    ".venv/",
    "venv/",
    "__pycache__/",
    ".mypy_cache/",
    ".pytest_cache/",
    ".ruff_cache/",
    ".tox/",
    ".next/",
    "target/",
    ".gradle/",
    ".DS_Store",
)


class CheckpointError(RuntimeError):
    pass


def default_checkpoints_dir() -> Path:
    # Read at call time so tests (and QUARK_HOME-style overrides) can move it.
    return CHECKPOINTS_DIR


class CheckpointStore:
    def __init__(self, workspace: Path, root: Path | None = None):
        self.workspace = Path(workspace).expanduser().resolve()
        root = root if root is not None else default_checkpoints_dir()
        # Same folder name as the workspace's sessions folder, so they're easy to match up.
        self.git_dir = root / workspace_dir(self.workspace).name
        self.disabled_reason: str | None = None
        if shutil.which("git") is None:
            self.disabled_reason = "git isn't installed, so files can't be checkpointed"

    @property
    def enabled(self) -> bool:
        return self.disabled_reason is None

    # -- git plumbing -----------------------------------------------------------------

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            GIT_DIR=str(self.git_dir),
            GIT_WORK_TREE=str(self.workspace),
            GIT_AUTHOR_NAME="quark",
            GIT_AUTHOR_EMAIL="quark@localhost",
            GIT_COMMITTER_NAME="quark",
            GIT_COMMITTER_EMAIL="quark@localhost",
            GIT_TERMINAL_PROMPT="0",
        )
        return env

    def _git(self, args: list[str], input: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess:
        command = [
            "git",
            "-c", "core.autocrlf=false",
            "-c", "core.safecrlf=false",
            "-c", "core.quotepath=off",
            "-c", "core.longpaths=true",
            "-c", "commit.gpgsign=false",
            "-c", "gc.auto=0",
            "-c", "advice.addEmbeddedRepo=false",
            *args,
        ]
        result = subprocess.run(
            command, cwd=self.workspace, env=self._env(), input=input, capture_output=True, timeout=120
        )
        if check and result.returncode != 0:
            raise CheckpointError(result.stderr.decode(errors="replace").strip() or f"git {args[0]} failed")
        return result

    def _ensure_repo(self) -> None:
        if (self.git_dir / "HEAD").is_file():
            return
        self.git_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._git(["init", "-q"])
        info = self.git_dir / "info"
        info.mkdir(exist_ok=True)
        (info / "exclude").write_text("\n".join(DEFAULT_EXCLUDES) + "\n", encoding="utf-8")
        # The project's own .git/info/exclude, if any, applies too.
        own = self.workspace / ".git" / "info" / "exclude"
        if own.is_file():
            with (info / "exclude").open("a", encoding="utf-8") as handle:
                handle.write(own.read_text(encoding="utf-8", errors="replace") + "\n")
        count = self._git(["ls-files", "-z", "--others", "--exclude-standard"]).stdout.count(b"\0")
        if count > MAX_FILES:
            shutil.rmtree(self.git_dir, ignore_errors=True)
            raise CheckpointError(
                f"the workspace has {count:,} files (more than {MAX_FILES:,}), too many to checkpoint"
            )

    def _head(self) -> str | None:
        result = self._git(["rev-parse", "-q", "--verify", "HEAD^{commit}"], check=False)
        return result.stdout.decode().strip() or None

    def _stage_all(self) -> None:
        self._git(["add", "-A", "--ignore-errors", "."], check=False)
        # Leave out (and stop tracking) anything too big to be worth keeping a copy of.
        listed = self._git(["ls-files", "-z", "--cached"]).stdout.decode(errors="surrogateescape")
        big = []
        for name in filter(None, listed.split("\0")):
            try:
                if (self.workspace / name).stat().st_size > MAX_FILE_BYTES:
                    big.append(name)
            except OSError:
                continue
        if big:
            self._git(
                ["rm", "-q", "--cached", "--ignore-unmatch", "--pathspec-from-file=-", "--pathspec-file-nul"],
                input="\0".join(big).encode(errors="surrogateescape"),
            )

    # -- public API -------------------------------------------------------------------

    def snapshot(self, label: str = "checkpoint") -> str:
        """Records the workspace's current files and returns the snapshot's id (a commit
        in the shadow repository). Reuses the previous snapshot's id when nothing changed.
        Raises CheckpointError if it can't (and disables the store for good when the
        workspace is too big)."""
        if not self.enabled:
            raise CheckpointError(self.disabled_reason or "checkpoints are off")
        try:
            self._ensure_repo()
        except CheckpointError as exc:
            if "too many" in str(exc):
                self.disabled_reason = str(exc)
            raise
        self._stage_all()
        tree = self._git(["write-tree"]).stdout.decode().strip()
        head = self._head()
        if head is not None:
            head_tree = self._git(["rev-parse", f"{head}^{{tree}}"]).stdout.decode().strip()
            if head_tree == tree:
                return head
        args = ["commit-tree", tree, "-m", label]
        if head is not None:
            args[2:2] = ["-p", head]
        commit = self._git(args).stdout.decode().strip()
        self._git(["update-ref", "HEAD", commit])
        self._pack_now_and_then()
        return commit

    PACK_EVERY = 50  # snapshots between two looks at whether the store needs packing

    def _pack_now_and_then(self) -> None:
        """Snapshots are loose, uncompressed-across-versions objects that only ever pile up:
        every PACK_EVERY snapshots, `git gc --auto` packs them (deltas between versions of the
        same file) once there are enough, in the background so no turn waits for it."""
        counter = self.git_dir / "quark-snapshots"
        try:
            count = int(counter.read_text() or 0) + 1 if counter.is_file() else 1
            counter.write_text(str(count))
        except (OSError, ValueError):
            return
        if count % self.PACK_EVERY:
            return
        try:
            subprocess.Popen(
                ["git", "gc", "--auto", "--quiet"],
                cwd=self.workspace, env=self._env(), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass

    def has(self, commit: str) -> bool:
        if not (self.git_dir / "HEAD").is_file():
            return False
        return self._git(["cat-file", "-e", f"{commit}^{{commit}}"], check=False).returncode == 0

    def changed_files(self, commit: str, other: str) -> list[tuple[str, str]]:
        """(status, path) for every file that differs between two snapshots: 'A' added in
        `other`, 'D' deleted in it, 'M' modified."""
        out = self._git(["diff", "--name-status", "-z", "--no-renames", commit, other]).stdout
        parts = out.decode(errors="surrogateescape").split("\0")
        return [(parts[i][:1], parts[i + 1]) for i in range(0, len(parts) - 1, 2) if parts[i]]

    def diff(self, commit: str, other: str) -> str:
        """A unified diff of the workspace's files from snapshot `commit` to `other`."""
        out = self._git(["diff", "--no-renames", "--no-color", commit, other]).stdout
        return out.decode(errors="replace")

    def restore(self, commit: str, until: str | None = None) -> "Restored":
        """Puts the workspace's files back the way they were in snapshot `commit`: files
        changed since are rewritten, files created since are deleted, deleted ones come
        back. With `until` (a later snapshot), only the files that changed between `commit`
        and `until` are put back, so changes made to other files afterwards (e.g. by hand)
        are kept. Files that were never snapshotted (ignored, too big) are left alone. The
        current state is snapshotted first, so the restore itself can be undone with
        another restore to `Restored.saved`."""
        if not self.has(commit):
            raise CheckpointError(f"checkpoint {commit[:12]} no longer exists")
        saved = self.snapshot("before restoring " + commit[:12])
        changes = self.changed_files(commit, saved)
        if until is not None and self.has(until):
            touched = {path for _, path in self.changed_files(commit, until)}
            changes = [(status, path) for status, path in changes if path in touched]
        to_delete = [path for status, path in changes if status == "A"]
        to_write = [path for status, path in changes if status != "A"]
        for path in to_delete:
            target = self.workspace / path
            if target.is_dir():
                continue  # a nested git repository, recorded but never copied
            try:
                target.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise CheckpointError(f"couldn't delete {path}: {exc}") from exc
            _remove_empty_parents(target.parent, self.workspace)
        if to_write:
            self._git(
                ["checkout", commit, "--pathspec-from-file=-", "--pathspec-file-nul"],
                input="\0".join(to_write).encode(errors="surrogateescape"),
            )
        self._stage_all()
        return Restored(files=sorted(p for _, p in changes), saved=saved)

    def log(self, limit: int = 20) -> list[tuple[str, str, str]]:
        """(id, date, label) of the most recent snapshots, newest first."""
        if self._head() is None:
            return []
        out = self._git(["log", f"-{limit}", "--format=%H%x00%ci%x00%s%x00"]).stdout.decode(errors="replace")
        parts = out.replace("\n", "").split("\0")
        return [(parts[i], parts[i + 1], parts[i + 2]) for i in range(0, len(parts) - 2, 3)]

    def resolve(self, prefix: str) -> str:
        result = self._git(["rev-parse", "-q", "--verify", f"{prefix}^{{commit}}"], check=False)
        commit = result.stdout.decode().strip()
        if not commit:
            raise CheckpointError(f"no checkpoint {prefix!r}")
        return commit


def _remove_empty_parents(directory: Path, stop: Path) -> None:
    while directory != stop and stop in directory.parents:
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent


@dataclass
class Restored:
    files: list[str] = field(default_factory=list)
    # Snapshot of the workspace taken just before restoring, to get it back.
    saved: str | None = None


@dataclass
class RewindResult:
    abandoned: Session | None
    back: int
    restored: list[str] = field(default_factory=list)
    saved: str | None = None
    # Why files weren't restored when they could have been, e.g. a git error.
    files_error: str | None = None

    def describe_files(self) -> str:
        """One line for the user about what happened to the files, or '' if nothing did."""
        if self.files_error:
            return f"Files were not restored: {self.files_error}."
        if not self.restored:
            return ""
        shown = ", ".join(self.restored[:5]) + (f" and {len(self.restored) - 5} more" if len(self.restored) > 5 else "")
        return (
            f"Restored {len(self.restored)} file(s): {shown}. "
            f"To get them back as they were: `quark checkpoints restore {self.saved[:12]}`."
        )


def undo_back(session: Session) -> int:
    """How many messages /undo drops: the last user message and everything after it."""
    for index in range(len(session.messages) - 1, -1, -1):
        if said_by_user(session.messages[index]):
            return len(session.messages) - index
    raise ValueError("Nothing to undo: this session has no turns yet.")


def restore_point(session: Session, cut: int) -> str | None:
    """The snapshot to go back to when keeping only `session.messages[:cut]`: the one
    taken before the first dropped response that changed files."""
    for message in session.messages[cut:]:
        if getattr(message, "checkpoint", None):
            return message.checkpoint
    return None


def end_point(session: Session, cut: int) -> str | None:
    """The snapshot taken when the last turn in `session.messages[cut:]` that changed
    files finished (Message.checkpoint_after), or None if it didn't finish (then every
    changed file is restored, not only the ones the agent touched)."""
    last_change = None
    for index in range(len(session.messages) - 1, cut - 1, -1):
        if getattr(session.messages[index], "checkpoint", None):
            last_change = index
            break
    if last_change is None:
        return None
    for message in session.messages[last_change:]:
        if getattr(message, "checkpoint_after", None):
            return message.checkpoint_after
    return None


def rewind_session(
    session: Session, back: int, store: CheckpointStore | None, restore_files: bool = True
) -> RewindResult:
    """Session.rewind() plus, unless `restore_files` is False, putting the workspace's
    files back as they were before the dropped messages changed them. Saves the session.
    Raises ValueError like Session.rewind()."""
    cut = len(session.messages) - back
    target = restore_point(session, cut) if 0 <= back <= len(session.messages) else None
    until = end_point(session, cut) if target else None
    abandoned = session.rewind(back)
    session.save()
    result = RewindResult(abandoned=abandoned, back=back)
    if not restore_files or target is None:
        return result
    if store is None or not store.enabled:
        result.files_error = (store.disabled_reason if store else None) or "checkpoints are off"
        return result
    try:
        restored = store.restore(target, until=until)
    except (CheckpointError, OSError, subprocess.SubprocessError) as exc:
        result.files_error = str(exc)
        return result
    result.restored, result.saved = restored.files, restored.saved
    if abandoned is not None and abandoned.parent is not None and restored.files:
        # What the files looked like on the abandoned branch, to go back to it later.
        abandoned.parent["files"] = restored.saved
        abandoned.save()
    return result


def parse_rewind_flags(argument: str) -> tuple[str, bool]:
    """Strips '--keep-files' from a /rewind or /undo argument: (rest, restore_files)."""
    words = argument.split()
    keep = "--keep-files" in words
    return " ".join(w for w in words if w != "--keep-files"), not keep


def rewind_command(agent, argument: str, undo: bool = False) -> RewindResult:
    """What /rewind <n> [--keep-files] and /undo [--keep-files] do, for every front end:
    rewinds `agent`'s session (and its files, unless --keep-files). Raises ValueError with
    a message for the user on a bad argument or nothing to undo."""
    from .commands import parse_rewind_argument

    rest, restore_files = parse_rewind_flags(argument)
    if undo:
        if rest:
            raise ValueError("Usage: /undo [--keep-files]")
        back = undo_back(agent.session)
    else:
        back = parse_rewind_argument(rest)
    result = rewind_session(agent.session, back, getattr(agent, "checkpoints", None), restore_files=restore_files)
    agent.invalidate_usage()
    return result


def describe_rewind(result: RewindResult, undo: bool = False) -> str:
    """The first line shown after /rewind or /undo (before any summary of the abandoned branch)."""
    what = "Undid the last turn" if undo else f"Rewound {result.back} message(s)"
    if result.abandoned is None:
        text = f"{what}. Nothing to archive."
    else:
        text = f"{what}, archived as '{result.abandoned.name}' (see /tree)."
    files = result.describe_files()
    return f"{text} {files}" if files else text


MAX_DIFF_CHARS = 30_000


MAX_TURN_FILES = 30  # files listed under one answer for download; more is a bulk change


def turn_files(store: "CheckpointStore | None", messages: list) -> list[str]:
    """The files one turn (its messages after the user's) added or changed in the workspace,
    however it did it: its file tools, a command (a PDF a script made), a helper agent. From
    the snapshot taken before its first change to the one taken when it ended; [] when the
    turn changed nothing, didn't finish, or checkpoints are off. Paths relative to the
    workspace, at most MAX_TURN_FILES, deleted files left out."""
    if store is None or not store.enabled:
        return []
    before = next((m.checkpoint for m in messages if getattr(m, "checkpoint", None)), None)
    after = next((m.checkpoint_after for m in reversed(messages) if getattr(m, "checkpoint_after", None)), None)
    if before is None or after is None:
        return []
    try:
        changed = store.changed_files(before, after)  # a snapshot that's gone: CheckpointError
    except (CheckpointError, OSError, subprocess.SubprocessError):
        return []
    return [path for status, path in changed if status in ("A", "M")][:MAX_TURN_FILES]


def last_turn_diff(agent) -> str:
    """/diff: what the most recent turn that changed files did to them, as a unified diff, from
    the checkpoint taken before its first change to the one taken when it ended."""
    store = getattr(agent, "checkpoints", None)
    if store is None or not store.enabled:
        return "File checkpoints are off, so there's no diff to show (they are on unless --no-checkpoints)."
    messages = agent.session.messages
    end = len(messages)
    while end > 0:
        start = end - 1
        while start >= 0 and not said_by_user(messages[start]):
            start -= 1
        if start < 0:
            break
        turn = messages[start:end]
        before = next((m.checkpoint for m in turn if getattr(m, "checkpoint", None)), None)
        if before is not None:
            after = next((m.checkpoint_after for m in reversed(turn) if getattr(m, "checkpoint_after", None)), None)
            try:
                if after is None or not store.has(after):
                    after = store.snapshot("diff")  # an unfinished turn: compare with the files now
                if not store.has(before):
                    return "That turn's checkpoint is gone, so its diff can't be shown."
                diff = store.diff(before, after)
            except CheckpointError as exc:
                return f"Error: {exc}"
            asked = " ".join(messages[start].content.split())[:60]
            ago = "the last turn" if end == len(messages) else "an earlier turn (the last ones didn't change files)"
            if not diff.strip():
                return f"Files changed in {ago} ('{asked}') are back as they were: no difference left."
            cut = ""
            if len(diff) > MAX_DIFF_CHARS:
                diff, cut = diff[:MAX_DIFF_CHARS], "\n[diff cut: it's longer]"
            files = len(store.changed_files(before, after))
            return f"Changes from {ago} ('{asked}'), {files} file(s):\n```diff\n{diff.rstrip()}{cut}\n```"
        end = start
    return "No turn in this conversation has changed files yet."
