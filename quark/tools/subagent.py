from __future__ import annotations

import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from ..config import subprocess_env
from ..providers.base import Provider
from .approval import ApprovalCallback, approve_all, stdin_approver
from .base import Tool
from .cancel import is_cancelled
from .search import _is_skipped_dir

SPAWN_QUESTION = "Spawn a side agent?"
# Side agents are meant for one bounded sub-task, not an open-ended session, so they
# get a much smaller budget than the default (quark.agent.MAX_TOOL_ITERATIONS).
MAX_SIDE_AGENT_ITERATIONS = 12

SIDE_AGENT_SYSTEM_PROMPT = (
    "You are a short-lived side agent working alone in an isolated copy of a project, spawned "
    "to finish one bounded sub-task. There is no one to chat with: do the task, then give your "
    "final answer. Don't ask clarifying questions; make a reasonable choice and say what you "
    "assumed."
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


class SpawnAgentTool(Tool):
    name = "spawn_agent"
    approval_question = SPAWN_QUESTION
    description = (
        "Delegate a bounded, self-contained sub-task to a short-lived side agent that works "
        "alone in its own isolated copy of the workspace (a git worktree on a throwaway branch, "
        "or a plain directory copy outside a git repository) and never sees this conversation. "
        "Good for something you can describe completely in one message and check on its own, "
        "e.g. 'add docstrings to every function in utils.py' or 'write unit tests for parser.py'. "
        "In a git workspace, its file changes are merged back into the real workspace "
        "automatically when it finishes (a clean 3-way merge; anything that doesn't apply "
        "cleanly is left with normal conflict markers to resolve, same as a merge conflict) — "
        "re-read a file after this returns rather than assuming its old content still holds. "
        "Outside a git repository there's no safe way to merge, so you get back its final "
        "answer and where to find its isolated copy to merge by hand instead. Each call needs "
        "approval."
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

    def __init__(self, workspace: Path, provider: Provider, confirm: ApprovalCallback | None = None):
        self.workspace = workspace
        self.provider = provider
        self.confirm = confirm if confirm is not None else stdin_approver(SPAWN_QUESTION, "--subagents-mode auto")
        if self.confirm is approve_all:
            self.description = self.description.replace(" Each call needs approval.", "")

    def run(self, task: str) -> str:
        if not task.strip():
            return "Error: task is empty"
        if not self.confirm(task if len(task) <= 200 else task[:197] + "..."):
            return "Error: side agent rejected by user"
        if is_cancelled():
            return "Error: side agent not started: stopped by the user"

        is_git = _is_git_repo(self.workspace)
        branch = f"quark-agent-{uuid.uuid4().hex[:8]}"
        isolated = Path(tempfile.mkdtemp(prefix="quark-agent-"))
        base_commit = None

        if is_git:
            # Captured before the side agent touches anything: the common ancestor
            # for the 3-way merge back, whatever the real workspace's own working
            # tree looks like by the time the side agent finishes.
            base_commit = _run_git(["rev-parse", "HEAD"], self.workspace).stdout.strip()
            created = _run_git(["worktree", "add", "-b", branch, str(isolated)], self.workspace)
            if created.returncode != 0:
                shutil.rmtree(isolated, ignore_errors=True)
                return f"Error: could not create an isolated worktree: {created.stderr.strip()}"
        else:
            try:
                _copy_workspace(self.workspace, isolated)
            except OSError as exc:
                shutil.rmtree(isolated, ignore_errors=True)
                return f"Error: could not copy the workspace: {exc}"

        answer = self._run_side_agent(isolated, task)

        if not is_git:
            location = (
                f"isolated copy at {isolated} (not under version control; copy over what you "
                "want to keep, then delete the directory yourself)"
            )
            return f"{answer}\n\n[Side agent finished. Its work is in an {location}.]"

        merged, conflicted, error = self._merge_back(isolated, base_commit)
        if error:
            location = (
                f"isolated git worktree at {isolated} on branch '{branch}' (review with "
                f"`git -C {self.workspace} diff HEAD...{branch}`, then merge it or discard it "
                f"with `git -C {self.workspace} worktree remove --force {isolated} && "
                f"git -C {self.workspace} branch -D {branch}`)"
            )
            return (
                f"{answer}\n\n[Side agent finished, but its changes couldn't be merged "
                f"automatically ({error}). Its work is in an {location}.]"
            )

        self._discard_worktree(isolated, branch)
        if not merged and not conflicted:
            return f"{answer}\n\n[No files changed.]"
        if conflicted:
            return (
                f"{answer}\n\n[Side agent finished; its changes were merged into the workspace. "
                f"Merged cleanly: {', '.join(merged) or '(none)'}. Left with conflict markers to "
                f"resolve, same as a merge conflict: {', '.join(conflicted)}.]"
            )
        return f"{answer}\n\n[Side agent finished; its changes were merged into the workspace. Changed: {', '.join(merged)}]"

    def _run_side_agent(self, isolated: Path, task: str) -> str:
        # Deferred: quark.agent and quark.tools (this package, mid-definition of
        # default_registry when this module is first imported) would otherwise cycle.
        from ..agent import Agent
        from ..session import MemorySession
        from . import default_registry

        side_tools = default_registry(workspace=isolated)
        side_agent = Agent(
            provider=self.provider,
            tools=side_tools,
            session=MemorySession(name=f"side-{isolated.name}"),
            system_prompt=SIDE_AGENT_SYSTEM_PROMPT,
            max_tool_iterations=MAX_SIDE_AGENT_ITERATIONS,
        )
        try:
            return side_agent.step(task)
        except Exception as exc:  # noqa: BLE001 - surface it as a tool result, not a crash
            return f"Error: side agent failed: {exc}"

    @staticmethod
    def _changed_files(isolated: Path) -> list[str]:
        status = _run_git(["status", "--porcelain"], isolated)
        return [line[3:] for line in status.stdout.splitlines() if line.strip()]

    def _merge_back(self, isolated: Path, base_commit: str) -> tuple[list[str], list[str], str | None]:
        """3-way merges every file the side agent touched into the real workspace, using
        `git merge-file` directly on file content rather than `git apply`/`git merge` —
        those need the real workspace's index and working tree to already match, which
        isn't true in general (the user, or another side agent, may have touched it
        meanwhile). `base_commit` is the workspace's HEAD at the moment `isolated` was
        created: the common ancestor for the merge. Binary-safe (works in bytes, never
        decodes). Returns (files merged cleanly — including a clean create or delete,
        files left with conflict markers to resolve by hand, a fatal error if a file
        couldn't even be read)."""
        changed = self._changed_files(isolated)
        if not changed:
            return [], [], None
        merged: list[str] = []
        conflicted: list[str] = []
        try:
            with tempfile.TemporaryDirectory(prefix="quark-agent-merge-") as scratch:
                base_dir = Path(scratch)
                for name in changed:
                    theirs_path = isolated / name
                    ours_path = self.workspace / name
                    theirs_exists = theirs_path.is_file()
                    ours_exists = ours_path.is_file()
                    shown = _run_git_bytes(["show", f"{base_commit}:{name}"], self.workspace)
                    base_bytes = shown.stdout if shown.returncode == 0 else None

                    if not theirs_exists:
                        # The side agent deleted it.
                        if not ours_exists:
                            continue
                        if base_bytes is not None and ours_path.read_bytes() == base_bytes:
                            ours_path.unlink()
                            merged.append(name)
                        else:
                            # The real workspace changed it too since base_commit — a
                            # delete-vs-modify conflict text markers can't represent,
                            # so leave it as is and flag it instead of guessing.
                            conflicted.append(name)
                        continue

                    theirs_bytes = theirs_path.read_bytes()
                    if not ours_exists:
                        ours_path.parent.mkdir(parents=True, exist_ok=True)
                        ours_path.write_bytes(theirs_bytes)
                        merged.append(name)
                        continue

                    ours_bytes = ours_path.read_bytes()
                    if ours_bytes == theirs_bytes:
                        merged.append(name)
                        continue

                    base_file = base_dir / "base"
                    ours_file = base_dir / "ours"
                    theirs_file = base_dir / "theirs"
                    base_file.write_bytes(base_bytes if base_bytes is not None else b"")
                    ours_file.write_bytes(ours_bytes)
                    theirs_file.write_bytes(theirs_bytes)
                    result = _run_git_bytes(
                        ["merge-file", "-p", str(ours_file), str(base_file), str(theirs_file)], self.workspace
                    )
                    ours_path.write_bytes(result.stdout)
                    (merged if result.returncode == 0 else conflicted).append(name)
        except OSError as exc:
            return [], [], f"couldn't merge: {exc}"
        return merged, conflicted, None

    def _discard_worktree(self, isolated: Path, branch: str) -> None:
        _run_git(["worktree", "remove", "--force", str(isolated)], self.workspace)
        _run_git(["branch", "-D", branch], self.workspace)


def build_subagent_tool(
    workspace: Path, provider: Provider | None, mode: str, confirm: ApprovalCallback | None = None
) -> SpawnAgentTool | None:
    if mode == "off" or provider is None:
        return None
    return SpawnAgentTool(workspace, provider, confirm=approve_all if mode == "auto" else confirm)
