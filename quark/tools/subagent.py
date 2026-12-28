from __future__ import annotations

import copy
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from ..config import subprocess_env
from ..providers.base import Provider
from ..user_agents import AgentDefinition, agent_roots, discover_agents
from .approval import ApprovalCallback, approve_all, stdin_approver
from .base import Tool, active_rules
from .cancel import is_cancelled
from .search import _is_skipped_dir

SPAWN_QUESTION = "Spawn a side agent?"
# Side agents are meant for one bounded sub-task, not an open-ended session, so they
# get a much smaller budget than the default (quark.agent.MAX_TOOL_ITERATIONS).
MAX_SIDE_AGENT_ITERATIONS = 12
# How much of the merged diff goes back to the main agent with the side agent's answer, so it
# can check the work without reading every changed file again.
MAX_DIFF_IN_RESULT = 4000
# Caches a side agent leaves behind when it runs code or tests (in a repository without a
# .gitignore for them): never merged back into the workspace.
CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"})
# Side agents that may run at the same time (config.resolve_max_agents sets it per run).
DEFAULT_MAX_PARALLEL = 4
# Free disk space left untouched when deciding how many copies of the project fit.
DISK_RESERVE_BYTES = 256 * 1024 * 1024
# How many files ignored by .gitignore are named when a side agent leaves some.
MAX_IGNORED_LISTED = 20

SIDE_AGENT_SYSTEM_PROMPT = (
    "You are a short-lived side agent working alone in an isolated copy of a project, spawned "
    "to finish one bounded sub-task. There is no one to chat with: do the task, then give your "
    "final answer. Don't ask clarifying questions; make a reasonable choice and say what you "
    "assumed. If you write tests, work out each expected value before you assert it, and run "
    "the tests you touched before answering; say in your answer whether they pass."
)


def _run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=subprocess_env())


def _run_git_bytes(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    """Like `_run_git`, but without text-mode decoding, for content that may be binary
    (a blob read with `git show`, or `git merge-file`'s own output)."""
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, env=subprocess_env())


def _is_git_repo(workspace: Path) -> bool:
    return _run_git(["rev-parse", "--is-inside-work-tree"], workspace).returncode == 0


# Files that tools make by themselves, never written by anyone: left out when they're new and
# untracked (a project with no .gitignore), so they don't show up as the user's changes.
GENERATED_DIRS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis"})
GENERATED_FILES = re.compile(r"(\.py[co]|^\.DS_Store|^Thumbs\.db)$")


def generated(name: str) -> bool:
    parts = name.split("/")
    return any(part in GENERATED_DIRS for part in parts[:-1]) or bool(GENERATED_FILES.search(parts[-1]))


def copy_uncommitted(top: Path, isolated: Path, unreadable: list[str] | None = None) -> list[str]:
    """Copies the uncommitted state of the repository at `top` (modified, new and deleted files,
    not ignored ones, nor new caches such as __pycache__) onto the worktree `isolated`. Returns
    the paths it touched."""
    touched: list[str] = []
    status = _run_git(["status", "--porcelain=v1", "-z", "-uall", "--no-renames"], top)
    for entry in status.stdout.split("\0"):
        if len(entry) < 4:
            continue
        name = entry[3:]
        if entry[:2] == "??" and generated(name):
            continue
        source, target = top / name, isolated / name
        if not _parents_inside(isolated, target):
            continue  # a link in the copy's own path would carry the write outside it
        if source.is_symlink():
            # Copied as a link, never followed: following one put whatever it points at (a key
            # the sandbox hides, say) into the copy as a plain file the agent can read.
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                if target.is_symlink() or target.exists():
                    target.unlink()
                os.symlink(os.readlink(source), target)
                touched.append(name)
            except OSError:  # Windows without the right to make links
                if unreadable is not None:
                    unreadable.append(name)
        elif source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                if target.is_symlink():
                    target.unlink()  # a tracked link here: copy2 would write where it points
                shutil.copy2(source, target)
                touched.append(name)
            except OSError:  # held open by another program (Windows), or not ours to read
                if unreadable is not None:
                    unreadable.append(name)
        elif target.is_symlink() or target.is_file():
            target.unlink()
            touched.append(name)
    return touched


def _parents_inside(root: Path, target: Path) -> bool:
    """True when no folder between `root` and `target` is a link (git doesn't follow them, a
    copy that writes through one lands outside `root`). A link that is there is replaced by a
    folder, as the path is in the repository being copied."""
    current = root
    for part in target.relative_to(root).parts[:-1]:
        current = current / part
        if current.is_symlink():
            try:
                current.unlink()
            except OSError:
                return False
        elif current.exists() and not current.is_dir():
            return False
    return True


def _copy_workspace(workspace: Path, destination: Path) -> None:
    def ignore(_directory: str, names: list[str]) -> list[str]:
        return [name for name in names if _is_skipped_dir(name)]

    # Links are copied as links, never followed: following one copied whatever it points at
    # (a folder the sandbox hides, or a whole disk past the size check, which doesn't follow
    # them either), and merging back wrote through it, outside the workspace.
    shutil.copytree(workspace, destination, ignore=ignore, symlinks=True, dirs_exist_ok=True)


# Outside git a side agent works on two full copies of the workspace: past these, refuse
# rather than spend minutes (and gigabytes) copying, say, a home folder.
MAX_COPY_FILES = 20_000
MAX_COPY_BYTES = 500 * 1024 * 1024


def _too_big_to_copy(workspace: Path) -> str | None:
    files = size = 0
    for directory, dirnames, filenames in os.walk(workspace):
        dirnames[:] = [name for name in dirnames if not _is_skipped_dir(name)]
        for filename in filenames:
            files += 1
            try:
                size += (Path(directory) / filename).lstat().st_size
            except OSError:
                pass
            if files > MAX_COPY_FILES or size > MAX_COPY_BYTES:
                return (
                    f"the workspace is too big to copy for it (over {MAX_COPY_FILES:,} files or "
                    f"{MAX_COPY_BYTES // 1024 // 1024} MB); make it a git repository, whose side agents "
                    "work in a worktree instead, or point Quark at a smaller folder"
                )
    return None


def _workspace_bytes(workspace: Path) -> int:
    """About how much disk one side agent's copy of the workspace takes: the files git
    checks out into a worktree, or (outside git) the files a plain copy takes, twice
    (the copy and the base it is merged against)."""
    if _is_git_repo(workspace):
        listed = _run_git(["ls-files", "-z", "--cached", "--others", "--exclude-standard"], workspace)
        total = 0
        top = Path(_run_git(["rev-parse", "--show-toplevel"], workspace).stdout.strip() or workspace)
        prefix = _run_git(["rev-parse", "--show-prefix"], workspace).stdout.strip()
        for name in listed.stdout.split("\0"):
            if name:
                try:
                    total += (top / prefix / name).lstat().st_size
                except OSError:
                    pass
        return total
    total = 0
    for directory, dirnames, filenames in os.walk(workspace):
        dirnames[:] = [name for name in dirnames if not _is_skipped_dir(name)]
        for filename in filenames:
            try:
                total += (Path(directory) / filename).lstat().st_size
            except OSError:
                pass
    return 2 * total


def _tree_files(root: Path) -> dict[str, Path]:
    """Every regular file under `root`, by its '/'-separated relative path, skipping the
    same directories `_copy_workspace` does."""
    files: dict[str, Path] = {}
    for directory, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if not _is_skipped_dir(name)]
        for filename in filenames:
            path = Path(directory) / filename
            if path.is_file() and not path.is_symlink():
                files[path.relative_to(root).as_posix()] = path
    return files


MAX_LINE_MERGE_LINES = 20_000


def _line_changes(base: list[str], other: list[str]) -> list[tuple[int, int, list[str]]]:
    """The changes from `base` to `other` as (start, end, new lines) over base's lines."""
    from difflib import SequenceMatcher

    matcher = SequenceMatcher(None, base, other, autojunk=False)
    return [(i1, i2, other[j1:j2]) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal"]


def _merge_side_by_side(base: bytes, ours: bytes, theirs: bytes) -> bytes | None:
    """A text merge for what `git merge-file` calls a conflict only because the two changes
    touch neighbouring lines (two side agents editing lines 1 and 2): when no line of the
    original was changed by both, apply both. None when they really overlap, or for text
    that isn't UTF-8 or is too long to compare."""
    try:
        texts = [data.decode("utf-8") for data in (base, ours, theirs)]
    except UnicodeDecodeError:
        return None
    base_lines, ours_lines, theirs_lines = (text.splitlines(keepends=True) for text in texts)
    if max(len(base_lines), len(ours_lines), len(theirs_lines)) > MAX_LINE_MERGE_LINES:
        return None
    changes = sorted(
        [(*change, 0) for change in _line_changes(base_lines, ours_lines)]
        + [(*change, 1) for change in _line_changes(base_lines, theirs_lines)],
        key=lambda change: (change[0], change[1]),
    )
    for previous, current in zip(changes, changes[1:]):
        if previous[3] == current[3]:
            continue
        p_start, p_end, c_start, c_end = previous[0], previous[1], current[0], current[1]
        if c_start < p_end or (c_start == p_start and (p_start == p_end or c_start == c_end)):
            return None  # the same lines, or two insertions at one place
    merged: list[str] = []
    position = 0
    for start, end, lines, _ in changes:
        merged.extend(base_lines[position:start])
        merged.extend(lines)
        position = end
    merged.extend(base_lines[position:])
    return "".join(merged).encode("utf-8")


def _merge_files(
    items: list[tuple[str, Path, Path, bytes | None]], cwd: Path, notes: list[str] | None = None
) -> tuple[list[str], list[str], list[str]]:
    """3-way merges each (label, ours_path, theirs_path, base_bytes) into ours_path with
    `git merge-file` on file content — no repository or clean index needed, binary-safe
    (bytes in, bytes out). Returns (labels merged cleanly — including a clean create or
    delete, labels left with conflict markers, labels that couldn't be merged at all and
    were left untouched)."""
    merged: list[str] = []
    conflicted: list[str] = []
    unmerged: list[str] = []
    with tempfile.TemporaryDirectory(prefix="quark-agent-merge-") as scratch:
        scratch_dir = Path(scratch)
        for label, ours_path, theirs_path, base_bytes in items:
            ours_bytes = ours_path.read_bytes() if ours_path.is_file() else None

            if not theirs_path.is_file():
                # The side agent deleted it.
                if ours_bytes is None:
                    continue
                if ours_bytes == base_bytes:
                    ours_path.unlink()
                    merged.append(label)
                else:
                    # Changed in the workspace meanwhile: keep that, don't guess, and say so (a
                    # deletion has no conflict markers to show it).
                    if notes is not None:
                        notes.append(
                            f"{label}: the side agent deleted it, but it changed in the workspace "
                            "meanwhile, so the workspace's version was kept"
                        )
                    else:
                        conflicted.append(label)
                continue

            theirs_bytes = theirs_path.read_bytes()
            if ours_bytes is None:
                if base_bytes is not None:
                    # Deleted in the workspace meanwhile, changed by the side agent.
                    unmerged.append(label)
                    continue
                ours_path.parent.mkdir(parents=True, exist_ok=True)
                ours_path.write_bytes(theirs_bytes)
                merged.append(label)
                continue
            if ours_bytes == theirs_bytes:
                merged.append(label)
                continue
            if ours_bytes == base_bytes:
                ours_path.write_bytes(theirs_bytes)
                merged.append(label)
                continue

            files = {"ours": ours_bytes, "base": base_bytes or b"", "theirs": theirs_bytes}
            for role, content in files.items():
                (scratch_dir / role).write_bytes(content)
            result = _run_git_bytes(
                [
                    "merge-file", "-p",
                    "-L", "workspace", "-L", "before side agent", "-L", "side agent",
                    str(scratch_dir / "ours"), str(scratch_dir / "base"), str(scratch_dir / "theirs"),
                ],
                cwd,
            )
            if result.returncode < 0 or result.returncode > 127:
                # merge-file failed outright (e.g. a binary file): its output is not a
                # merge, so writing it would wipe the workspace's copy.
                unmerged.append(label)
                continue
            if result.returncode != 0:
                side_by_side = _merge_side_by_side(base_bytes or b"", ours_bytes, theirs_bytes)
                if side_by_side is not None:
                    ours_path.write_bytes(side_by_side)
                    merged.append(label)
                    continue
            ours_path.write_bytes(result.stdout)
            (merged if result.returncode == 0 else conflicted).append(label)
    return merged, conflicted, unmerged


def _summary(
    answer: str, merged: list[str], conflicted: list[str], unmerged: list[str], kept: str, notes: list[str] | None = None
) -> str:
    text = _summary_text(answer, merged, conflicted, unmerged, kept)
    if notes:
        text += "\n[Also: " + "; ".join(notes) + ".]"
    return text


def _summary_text(answer: str, merged: list[str], conflicted: list[str], unmerged: list[str], kept: str) -> str:
    if unmerged:
        return (
            f"{answer}\n\n[Side agent finished. Merged into the workspace: "
            f"{', '.join(merged) or '(none)'}. Left with conflict markers to resolve: "
            f"{', '.join(conflicted) or '(none)'}. Couldn't be merged at all (binary, or "
            f"deleted in the workspace meanwhile), so the side agent's version is still in "
            f"{kept}: {', '.join(unmerged)}.]"
        )
    if not merged and not conflicted:
        return f"{answer}\n\n[No files changed.]"
    if conflicted:
        return (
            f"{answer}\n\n[Side agent finished; its changes were merged into the workspace. "
            f"Merged cleanly: {', '.join(merged) or '(none)'}. Left with conflict markers to "
            f"resolve, same as a merge conflict: {', '.join(conflicted)}.]"
        )
    return f"{answer}\n\n[Side agent finished; its changes were merged into the workspace. Changed: {', '.join(merged)}]"


class SpawnAgentTool(Tool):
    name = "spawn_agent"
    approval_question = SPAWN_QUESTION

    def permission_subject(self, arguments):
        return str(arguments.get("agent") or "")
    description = (
        "Delegate a bounded, self-contained sub-task to a short-lived side agent that works "
        "alone in its own isolated copy of the workspace, including your uncommitted changes (a "
        "throwaway git worktree, or a plain directory copy outside a git repository), and never "
        "sees this conversation. "
        "Good for something you can describe completely in one message and check on its own, "
        "e.g. 'add docstrings to every function in utils.py' or 'write unit tests for parser.py'. "
        "Its file changes are merged back into the real workspace "
        "automatically when it finishes (a clean 3-way merge; anything that doesn't apply "
        "cleanly is left with normal conflict markers to resolve, same as a merge conflict) — "
        "re-read a file after this returns rather than assuming its old content still holds. "
        "Each call needs approval."
    )
    parameters = {
        "type": "object",
        "properties": {
            "task": {
                "type": "string",
                "description": "A complete, self-contained description of the sub-task.",
            },
        },
        "required": ["task"],
    }

    def __init__(
        self,
        workspace: Path,
        provider: Provider,
        confirm: ApprovalCallback | None = None,
        agents: list[AgentDefinition] | None = None,
    ):
        self.workspace = workspace
        self.provider = provider
        self.confirm = confirm if confirm is not None else stdin_approver(SPAWN_QUESTION, "--subagents-mode auto")
        # Serializes what touches the real workspace or its repository (creating a worktree,
        # copying, merging back), so several side agents can run at the same time.
        self._workspace_lock = threading.Lock()
        if self.confirm is approve_all:
            self.description = self.description.replace(" Each call needs approval.", "")
        # Named subagents from .agents/agents/*.md, .claude/agents/*.md, ... (see
        # quark/user_agents.py), keyed by lower-cased name.
        self.agents = {agent.name.lower(): agent for agent in agents or []}
        # Set by whoever builds the agent: the run's named providers (routing.Profiles), for a
        # subagent's `profile:`, and the main agent's run_shell, whose approval, sandbox and
        # network settings a subagent that lists Bash/run_shell in its `tools` gets.
        self.profiles = None
        self.shell_template = None
        # Set by the agent each turn: Momentum starts side agents without asking (agent.step).
        self.auto_approved = False
        if self.agents:
            listing = "\n".join(f"- {agent.name}: {agent.description}" for agent in self.agents.values())
            self.description += (
                " Pass `agent` to run one of the project's or user's named subagents instead of a "
                "generic one: it gets that agent's own instructions, tools and model. When a "
                "task matches one's description, use it. Available:\n" + listing
            )
            self.parameters = copy.deepcopy(self.parameters)
            self.parameters["properties"]["agent"] = {
                "type": "string",
                "enum": [agent.name for agent in self.agents.values()],
                "description": "Optional: the named subagent to run the task with.",
            }
        self.set_max_parallel(self.max_parallel)

    max_parallel = DEFAULT_MAX_PARALLEL
    PARALLEL_NOTE = (
        " Several spawn_agent calls in one response run at the same time (up to {n}), each in "
        "its own copy, so split independent work into separate calls."
    )

    def set_max_parallel(self, limit: int) -> None:
        """How many side agents may run at once; the model is told when they run in parallel."""
        self.max_parallel = max(1, int(limit))
        self.description = self.description.split(" Several spawn_agent calls")[0]
        if self.parallel_safe and self.max_parallel > 1:
            base, sep, rest = self.description.partition(" Pass `agent`")
            self.description = base + self.PARALLEL_NOTE.format(n=self.max_parallel) + sep + rest

    def parallel_limit(self, wanted: int) -> tuple[int, str | None]:
        """How many of `wanted` side agents to start at once: the configured limit, lowered
        when the disk can't hold that many copies of the project. Returns it with a note for
        the user when it had to be lowered."""
        limit = max(1, min(wanted, self.max_parallel))
        if limit == 1:
            return 1, None
        try:
            each = _workspace_bytes(self.workspace)
            free = shutil.disk_usage(tempfile.gettempdir()).free - DISK_RESERVE_BYTES
        except OSError:
            return limit, None
        if each <= 0:
            return limit, None
        fits = max(1, int(free // each))
        if fits >= limit:
            return limit, None
        return fits, (
            f"Running {fits} side agent(s) at a time instead of {limit}: each needs a copy of the "
            f"project (about {each // 1024 // 1024 + 1} MB) and the disk has room for {fits}."
        )

    @property
    def parallel_safe(self) -> bool:
        """Several calls may run at once only when none of them stops to ask for approval."""
        return self.confirm is approve_all or self.auto_approved

    def run(self, task: str, agent: str | None = None) -> str:
        if not task.strip():
            return "Error: task is empty"
        definition = None
        if agent:
            definition = self.agents.get(agent.strip().lower())
            if definition is None:
                known = ", ".join(a.name for a in self.agents.values()) or "(none defined)"
                return f"Error: no subagent named '{agent}'. Available: {known}"
        preview = task if len(task) <= 200 else task[:197] + "..."
        if definition is not None:
            preview = f"[{definition.name}] {preview}"
        if not self.auto_approved and not self.ask(preview):
            return "Error: side agent rejected by user"
        if is_cancelled():
            return "Error: side agent not started: stopped by the user"

        isolated = Path(tempfile.mkdtemp(prefix="quark-agent-"))

        if not _is_git_repo(self.workspace):
            return self._run_without_git(isolated, task, definition)

        top = Path(_run_git(["rev-parse", "--show-toplevel"], self.workspace).stdout.strip())
        # The workspace may be a subdirectory of the repository: the side agent works in
        # the same subdirectory of its copy, never above it.
        prefix = _run_git(["rev-parse", "--show-prefix"], self.workspace).stdout.strip()
        with self._workspace_lock:
            unreadable: list[str] = []
            error = self._prepare_worktree(top, isolated, unreadable)
        if error is None:
            # Committing the snapshot only touches the side agent's own worktree.
            error = self._commit_snapshot(top, isolated)
        if error:
            shutil.rmtree(isolated, ignore_errors=True)
            return f"Error: could not create an isolated worktree: {error}"
        base_commit = _run_git(["rev-parse", "HEAD"], isolated).stdout.strip()

        answer = self._run_side_agent(isolated / prefix, task, definition)

        notes: list[str] = []
        if unreadable:
            # A file another program holds open (Windows locks it), or one we may not read: the
            # side agent works without its uncommitted changes rather than not at all.
            shown = ", ".join(unreadable[:MAX_IGNORED_LISTED])
            more = f" and {len(unreadable) - MAX_IGNORED_LISTED} more" if len(unreadable) > MAX_IGNORED_LISTED else ""
            notes.append(f"the side agent didn't see the uncommitted state of these files, which couldn't be read: {shown}{more}")
        # What the side agent changed is read from its own worktree, outside the lock, so other
        # side agents can merge meanwhile; only writing into the workspace is serialized.
        items = self._merge_items(top, isolated, base_commit, prefix)
        diff = self._diff(isolated, base_commit, prefix)
        ignored = self._ignored_files(isolated, prefix)
        with self._workspace_lock:
            merged, conflicted, unmerged = _merge_files(items, top, notes)
            kept = (
                f"its isolated worktree at {isolated} (remove it afterwards with "
                f"`git -C {top} worktree remove --force {isolated}`)"
            )
            if ignored:
                # Files .gitignore hides from the merge (an .env, a local config...): never
                # dropped silently; the worktree stays so they can be copied over.
                shown = ", ".join(ignored[:MAX_IGNORED_LISTED])
                more = f" and {len(ignored) - MAX_IGNORED_LISTED} more" if len(ignored) > MAX_IGNORED_LISTED else ""
                notes.append(
                    f"files ignored by .gitignore aren't merged, so these stay in {kept}: {shown}{more}"
                )
            if not unmerged and not ignored:
                self._discard_worktree(top, isolated)
        return _summary(answer, merged, conflicted, unmerged, kept, notes) + diff

    def _run_without_git(self, isolated: Path, task: str, definition: AgentDefinition | None = None) -> str:
        """Outside a git repository: the same merge back, with a second copy of the
        workspace taken at spawn time as the common ancestor instead of a commit."""
        too_big = _too_big_to_copy(self.workspace)
        if too_big:
            shutil.rmtree(isolated, ignore_errors=True)
            return f"Error: side agent not started: {too_big}"
        base = Path(tempfile.mkdtemp(prefix="quark-agent-base-"))
        try:
            with self._workspace_lock:
                _copy_workspace(self.workspace, base)
            _copy_workspace(base, isolated)
        except OSError as exc:
            shutil.rmtree(isolated, ignore_errors=True)
            shutil.rmtree(base, ignore_errors=True)
            return f"Error: could not copy the workspace: {exc}"
        answer = self._run_side_agent(isolated, task, definition)
        try:
            if shutil.which("git") is None:
                return (
                    f"{answer}\n\n[Side agent finished. Its work is in an isolated copy at {isolated} "
                    "(git isn't installed, so it couldn't be merged back automatically; copy over "
                    "what you want to keep, then delete the directory yourself).]"
                )
            before, after = _tree_files(base), _tree_files(isolated)
            items = []
            for name in sorted(before.keys() | after.keys()):
                base_bytes = before[name].read_bytes() if name in before else None
                theirs_bytes = after[name].read_bytes() if name in after else None
                if base_bytes != theirs_bytes:
                    items.append((name, self.workspace / name, isolated / name, base_bytes))
            notes: list[str] = []
            with self._workspace_lock:
                merged, conflicted, unmerged = _merge_files(items, self.workspace, notes)
        finally:
            shutil.rmtree(base, ignore_errors=True)
        kept = f"its isolated copy at {isolated} (delete it yourself afterwards)"
        if not unmerged:
            shutil.rmtree(isolated, ignore_errors=True)
        return _summary(answer, merged, conflicted, unmerged, kept, notes)

    @staticmethod
    def _prepare_worktree(top: Path, isolated: Path, unreadable: list[str] | None = None) -> str | None:
        """A detached worktree of HEAD, then the real workspace's uncommitted state
        (modified, new and deleted files, not ignored ones) copied on top and committed
        there as the snapshot the side agent starts from — so it sees what the main
        agent sees right now, not the last commit, and that snapshot is the common
        ancestor for the merge back. The snapshot commit lives only on the throwaway
        worktree's detached HEAD: it's never on a branch, and goes when the worktree does."""
        created = _run_git(["worktree", "add", "--detach", str(isolated), "HEAD"], top)
        if created.returncode != 0:
            return created.stderr.strip()
        copy_uncommitted(top, isolated, unreadable)
        return None

    def _commit_snapshot(self, top: Path, isolated: Path) -> str | None:
        _run_git(["add", "-A"], isolated)
        snapshot = _run_git(
            [
                "-c", "user.name=quark", "-c", "user.email=quark@localhost", "-c", "commit.gpgsign=false",
                "commit", "-q", "--no-verify", "--allow-empty", "-m", "quark side agent snapshot",
            ],
            isolated,
        )
        if snapshot.returncode != 0:
            with self._workspace_lock:
                _run_git(["worktree", "remove", "--force", str(isolated)], top)
            return snapshot.stderr.strip() or snapshot.stdout.strip()
        return None

    def _run_side_agent(self, isolated: Path, task: str, definition: AgentDefinition | None = None) -> str:
        # Deferred: quark.agent and quark.tools (this package, mid-definition of
        # default_registry when this module is first imported) would otherwise cycle.
        from ..agent import Agent
        from ..session import MemorySession
        from . import default_registry

        side_tools = default_registry(workspace=isolated)
        # The project's permission rules, not those of the temporary copy's folder.
        side_tools.rules = active_rules()
        # Its own copy (sharing the HTTP client and credentials), so side agents running at
        # the same time don't overwrite each other's per-turn settings on one object.
        provider = copy.copy(self.provider)
        base = self.provider
        system_prompt = SIDE_AGENT_SYSTEM_PROMPT
        max_iterations = MAX_SIDE_AGENT_ITERATIONS
        notes: list[str] = []
        if definition is not None:
            shell = self.shell_template
            if shell is not None and "run_shell" in definition.allowed_tools(["run_shell"])[0]:
                from .shell import RunShellTool

                # Only for a subagent that asks for it, and only when the main agent has a
                # shell: same approval (ask/auto), sandbox and network rules, in its own copy.
                side_shell = RunShellTool(
                    isolated,
                    confirm=shell.confirm,
                    sandbox=shell.sandbox,
                    network=shell.network,
                    windows_shell=shell.windows_shell,
                    allow_domains=shell.allow_domains,
                    allow_paths=shell.allow_paths,
                )
                side_shell.path_approver = shell.path_approver  # the main agent's front end asks
                if getattr(shell, "auto_isolated", False):
                    # Started by a Momentum turn: its commands run as the turn's do, sandboxed with
                    # the same network or refused (and listed in the turn's summary), never asked.
                    side_shell.auto_isolated = True
                    side_shell.isolated_network = shell.isolated_network
                    side_shell.refused_log = shell.refused_log
                    side_shell.isolation_pinned = True
                side_tools.register(side_shell)
            available = [tool.name for tool in side_tools.all()]
            allowed, unknown = definition.allowed_tools(available)
            for name in available:
                if name not in allowed:
                    side_tools.unregister(name)
            if unknown:
                notes.append(f"ignored tool names Quark doesn't have: {', '.join(unknown)}")
            if not allowed:
                return (
                    f"Error: subagent '{definition.name}' has none of the tools a side agent can use "
                    f"({', '.join(available)}); check `tools` in {definition.path}"
                )
            if definition.profile:
                try:
                    if self.profiles is None:
                        raise ValueError("no profiles are loaded in this run")
                    base = self.profiles.get(definition.profile)
                    provider = copy.copy(base)
                except Exception as exc:  # noqa: BLE001 - run on the current model instead
                    notes.append(f"profile '{definition.profile}' not available ({exc}), so it ran on {base.model}")
            model = definition.resolve_model(getattr(base, "name", ""))
            if model and model != base.model:
                # A shallow copy shares the HTTP client and credentials; only the model differs,
                # and the main agent's own provider is left as it was.
                provider = copy.copy(base)
                provider.model = model
            elif definition.model and definition.model.lower() != "inherit" and not model:
                notes.append(
                    f"model '{definition.model}' has no equivalent on this provider, so it ran on "
                    f"{base.model}"
                )
            if definition.prompt:
                system_prompt = f"{definition.prompt}\n\n{SIDE_AGENT_SYSTEM_PROMPT}"
            if definition.max_turns:
                # The agent file comes with the project (maybe a cloned repository): it may ask
                # for more room than the default, never more than a Build turn has.
                from ..agent import MAX_TOOL_ITERATIONS

                max_iterations = min(definition.max_turns, MAX_TOOL_ITERATIONS)
        side_agent = Agent(
            provider=provider,
            tools=side_tools,
            session=MemorySession(name=f"side-{isolated.name}"),
            system_prompt=system_prompt,
            max_tool_iterations=max_iterations,
        )
        try:
            answer = side_agent.step(task)
        except Exception as exc:  # noqa: BLE001 - surface it as a tool result, not a crash
            answer = f"Error: side agent failed: {exc}"
        finally:
            from .shell import isolated_cache_dir

            shutil.rmtree(isolated_cache_dir(isolated), ignore_errors=True)  # its copy's package cache
        if notes:
            answer += f"\n\n[Subagent '{definition.name}': {'; '.join(notes)}.]"
        return answer

    @staticmethod
    def _diff(isolated: Path, base_commit: str, prefix: str) -> str:
        """The side agent's changes as a unified diff, cut to MAX_DIFF_IN_RESULT characters."""
        shown = _run_git(
            [
                "diff", "--cached", "--no-renames", "--no-color", base_commit, "--", prefix or ".",
                *(f":(exclude,glob)**/{name}/**" for name in sorted(CACHE_DIRS)),
            ],
            isolated,
        ).stdout.strip()
        if not shown:
            return ""
        if len(shown) > MAX_DIFF_IN_RESULT:
            shown = shown[:MAX_DIFF_IN_RESULT].rstrip() + "\n... (diff cut; read the files for the rest)"
        return f"\n\nIts changes:\n```diff\n{shown}\n```"

    @staticmethod
    def _changed_files(isolated: Path, base_commit: str, prefix: str) -> list[str]:
        """Every file the side agent created, changed or deleted since the snapshot,
        repository-relative — including files inside directories it created, which a
        plain `git status --porcelain` would collapse to just the directory."""
        _run_git(["add", "-A"], isolated)
        diff = _run_git(
            ["diff", "--cached", "--name-only", "-z", "--no-renames", base_commit, "--", prefix or "."], isolated
        )
        return [
            name for name in diff.stdout.split("\0") if name and not CACHE_DIRS.intersection(name.split("/"))
        ]

    @staticmethod
    def _ignored_files(isolated: Path, prefix: str) -> list[str]:
        """Files the side agent left that .gitignore hides (so `git add -A` skips them),
        apart from caches and build/dependency folders, workspace-relative."""
        listed = _run_git(
            ["status", "--porcelain=v1", "-z", "--ignored=matching", "-uall", "--", prefix or "."], isolated
        )
        found = []
        for entry in listed.stdout.split("\0"):
            if not entry.startswith("!! "):
                continue
            name = entry[3:].rstrip("/")
            parts = name.split("/")
            if CACHE_DIRS.intersection(parts) or any(_is_skipped_dir(part) for part in parts[:-1]):
                continue
            if name.endswith((".pyc", ".pyo")):
                continue
            found.append(name[len(prefix):])
        return found

    def _merge_items(
        self, top: Path, isolated: Path, base_commit: str, prefix: str
    ) -> list[tuple[str, Path, Path, bytes | None]]:
        """The git case: every file changed since the snapshot commit, with its content at
        the snapshot, ready for _merge_files into `top`."""

        def base_of(name: str) -> bytes | None:
            shown = _run_git_bytes(["show", f"{base_commit}:{name}"], isolated)
            return shown.stdout if shown.returncode == 0 else None

        return [
            (name[len(prefix):], top / name, isolated / name, base_of(name))
            for name in self._changed_files(isolated, base_commit, prefix)
        ]

    def _merge_back(
        self, top: Path, isolated: Path, base_commit: str, prefix: str, notes: list[str] | None = None
    ) -> tuple[list[str], list[str], list[str]]:
        """Every file changed since the snapshot commit, merged into `top`."""
        return _merge_files(self._merge_items(top, isolated, base_commit, prefix), top, notes)

    @staticmethod
    def _discard_worktree(top: Path, isolated: Path) -> None:
        _run_git(["worktree", "remove", "--force", str(isolated)], top)
        shutil.rmtree(isolated, ignore_errors=True)


def build_subagent_tool(
    workspace: Path,
    provider: Provider | None,
    mode: str,
    confirm: ApprovalCallback | None = None,
    user_dir: Path | None = None,
) -> SpawnAgentTool | None:
    if mode == "off" or provider is None:
        return None
    workspace = Path(workspace) if workspace is not None else Path.cwd()
    agents = discover_agents(agent_roots(workspace, user_dir or Path.home() / ".quark"))
    return SpawnAgentTool(workspace, provider, confirm=approve_all if mode == "auto" else confirm, agents=agents)
