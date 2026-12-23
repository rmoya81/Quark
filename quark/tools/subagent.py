from __future__ import annotations

import copy
import os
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


def _copy_workspace(workspace: Path, destination: Path) -> None:
    def ignore(_directory: str, names: list[str]) -> list[str]:
        return [name for name in names if _is_skipped_dir(name)]

    shutil.copytree(workspace, destination, ignore=ignore, symlinks=False, dirs_exist_ok=True)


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


def _merge_files(
    items: list[tuple[str, Path, Path, bytes | None]], cwd: Path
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
                    # Changed in the workspace meanwhile: keep that, don't guess.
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
            ours_path.write_bytes(result.stdout)
            (merged if result.returncode == 0 else conflicted).append(label)
    return merged, conflicted, unmerged


def _summary(answer: str, merged: list[str], conflicted: list[str], unmerged: list[str], kept: str) -> str:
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

    @property
    def parallel_safe(self) -> bool:
        """Several calls may run at once only when none of them stops to ask for approval."""
        return self.confirm is approve_all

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
        if not self.ask(preview):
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
            error = self._prepare_worktree(top, isolated)
        if error:
            shutil.rmtree(isolated, ignore_errors=True)
            return f"Error: could not create an isolated worktree: {error}"
        base_commit = _run_git(["rev-parse", "HEAD"], isolated).stdout.strip()

        answer = self._run_side_agent(isolated / prefix, task, definition)

        with self._workspace_lock:
            merged, conflicted, unmerged = self._merge_back(top, isolated, base_commit, prefix)
            diff = self._diff(isolated, base_commit, prefix)
            kept = (
                f"its isolated worktree at {isolated} (remove it afterwards with "
                f"`git -C {top} worktree remove --force {isolated}`)"
            )
            if not unmerged:
                self._discard_worktree(top, isolated)
        return _summary(answer, merged, conflicted, unmerged, kept) + diff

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
            with self._workspace_lock:
                merged, conflicted, unmerged = _merge_files(items, self.workspace)
        finally:
            shutil.rmtree(base, ignore_errors=True)
        kept = f"its isolated copy at {isolated} (delete it yourself afterwards)"
        if not unmerged:
            shutil.rmtree(isolated, ignore_errors=True)
        return _summary(answer, merged, conflicted, unmerged, kept)

    @staticmethod
    def _prepare_worktree(top: Path, isolated: Path) -> str | None:
        """A detached worktree of HEAD, then the real workspace's uncommitted state
        (modified, new and deleted files, not ignored ones) copied on top and committed
        there as the snapshot the side agent starts from — so it sees what the main
        agent sees right now, not the last commit, and that snapshot is the common
        ancestor for the merge back. The snapshot commit lives only on the throwaway
        worktree's detached HEAD: it's never on a branch, and goes when the worktree does."""
        created = _run_git(["worktree", "add", "--detach", str(isolated), "HEAD"], top)
        if created.returncode != 0:
            return created.stderr.strip()
        status = _run_git(["status", "--porcelain=v1", "-z", "-uall", "--no-renames"], top)
        for entry in status.stdout.split("\0"):
            if len(entry) < 4:
                continue
            name = entry[3:]
            source, target = top / name, isolated / name
            if source.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            elif target.is_file():
                target.unlink()
        _run_git(["add", "-A"], isolated)
        snapshot = _run_git(
            [
                "-c", "user.name=quark", "-c", "user.email=quark@localhost", "-c", "commit.gpgsign=false",
                "commit", "-q", "--no-verify", "--allow-empty", "-m", "quark side agent snapshot",
            ],
            isolated,
        )
        if snapshot.returncode != 0:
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
                max_iterations = definition.max_turns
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

    def _merge_back(
        self, top: Path, isolated: Path, base_commit: str, prefix: str
    ) -> tuple[list[str], list[str], list[str]]:
        """The git case: every file changed since the snapshot commit, merged into `top`."""

        def base_of(name: str) -> bytes | None:
            shown = _run_git_bytes(["show", f"{base_commit}:{name}"], isolated)
            return shown.stdout if shown.returncode == 0 else None

        return _merge_files(
            [
                (name[len(prefix):], top / name, isolated / name, base_of(name))
                for name in self._changed_files(isolated, base_commit, prefix)
            ],
            top,
        )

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
