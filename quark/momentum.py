"""Momentum: a mode that keeps working until the request is done and checked.

Build mode ends a turn whenever the model stops calling tools, which a small model does early:
after a plan, after the first edit, after one failed command. In this mode Quark itself holds
the model to the task instead of relying on a long prompt:

- The model writes down checkable criteria (and, if it can, a command that proves the work)
  with the `goal` tool before it starts. They live in a file next to the session, so they
  survive compaction, a restart and a switch of front end, and they go into every request.
- When the model tries to stop with criteria still open, Quark sends it back to work, saying
  which ones are open. When it says it's done, Quark runs the check itself and, if it fails,
  hands the output back.
- Steps with no progress (no file changed, no criterion met) and repeated identical calls get
  one nudge to change approach; if nothing changes after that, the turn ends as stuck.
- A call the user or a deny rule refused is never retried in the same task: Quark answers it
  itself. Every tool still goes through the usual approvals, rules and sandbox.
- Limits on steps, minutes and (for priced models) dollars, set by the user, end the turn with
  a report; Esc / Stop ends it at once as in any mode.

The mode's name lives in NAME, so renaming it is a change here (and in the docs).
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .tools.base import Tool

NAME = "Momentum"
MODE = NAME.lower()
TOOL = "goal"
# The mode's icon where there's no SVG: the terminal prompt and Telegram. The web and desktop
# draw it (a ball with speed lines) in desktop/src/components/Icon.svelte, as "momentum".
GLYPH = "»"
EMOJI = "💨"

# Defaults for the limits; ~/.quark/config.json "momentum": {"steps", "minutes", "cost"}
# or the --momentum-* flags override them. 0 or null turns a limit off (steps can't be off).
DEFAULT_STEPS = 120
DEFAULT_MINUTES = 60.0
# Times Quark sends the model back to work in a row without anything getting done in between.
MAX_IDLE_NUDGES = 3
# Model requests in a row with no file changed and no criterion met before the first nudge.
STALL_STEPS = 8

PROMPT = (
    f"{NAME} mode: carry the request through to a finished, checked result.\n"
    f"- To change anything, first call {TOOL} with short criteria a person could check, and "
    "`check`: one command that proves the work (tests, build, running it), if there is one. "
    "Give each requirement the request states its own criterion (up to 12): a criterion that "
    "lumps several together gets ticked while one of them is still missing.\n"
    f"- Then work. When you have evidence a criterion holds, call {TOOL} with done=[numbers].\n"
    "- A plan, one edit or one passing command is a step, not the end. Don't ask whether to go on.\n"
    "- When something fails, read the error and try another way; never repeat an identical call.\n"
    "- A refused permission or deny rule is final: don't retry it or reach the same result another way.\n"
    f"- If you truly can't go on (information only the user has, a refusal), call {TOOL} with "
    "blocked=\"why\", then say what's done and what's missing.\n"
    "- For a question, explanation or review, just answer: no criteria needed."
)


REASSESS = (
    f"[{NAME}] The last steps repeat themselves or get nothing done. Stop and rethink: what does "
    "the evidence say, which assumption is wrong? Take a different approach, or if only the user "
    f"can unblock this, call {TOOL} with blocked."
)
ALREADY_REFUSED = (
    "Error: this exact call was already refused in this task, so Quark didn't run or ask it again. "
    "Don't work around it: do something else or report it as blocked."
)
# How many times per turn Quark runs the check itself (only after something changed) before it
# lets the turn end.
MAX_CHECKS = 6
CHECK_OUTPUT_CHARS = 3000


def refused(output: str) -> bool:
    """Whether a tool result is the user, a rule or a hook saying no (not the tool failing)."""
    return output.startswith(
        (
            "Error: refused by the permission rule",
            "Error: the user rejected",
            "Error: command rejected by user",
            "Error: a hook asked for the user's approval and it wasn't given",
            "Error: blocked by a hook",
        )
    ) or "The user refused and said what to do instead:" in output


def call_key(name: str, arguments: Any) -> str:
    """A refused call, as remembered in the goal: same tool, same arguments."""
    try:
        text = json.dumps(arguments, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(arguments)
    return f"{name} {text}"[:400]


def check_passed(output: str) -> bool:
    """Whether a run_shell result is a command that ran and exited 0."""
    if output.startswith("Error"):
        return False
    found = re.findall(r"\[exit code (-?\d+)\]", output)
    return bool(found) and found[-1] == "0"


@dataclass
class Goal:
    """What the model committed to, kept beside the session file."""

    request: str = ""
    criteria: list[str] = field(default_factory=list)
    done: list[int] = field(default_factory=list)  # 1-based criterion numbers
    check: str = ""
    check_result: str = ""  # "passed", "failed" or ""
    blocked: str = ""
    notes: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)  # calls refused in this task, as "name args"
    finished: bool = False
    changes: int = 0  # file changes that succeeded (write/edit/delete) while this goal was open

    def open_criteria(self) -> list[int]:
        return [n for n in range(1, len(self.criteria) + 1) if n not in self.done]

    def summary(self) -> str:
        """The goal as the model sees it in every request (short: local models pay for each token)."""
        lines = [f"Current {NAME} goal (your own criteria):"]
        for n, text in enumerate(self.criteria, 1):
            lines.append(f"{n}. [{'x' if n in self.done else ' '}] {text}")
        if self.check:
            state = f" (last run: {self.check_result})" if self.check_result else ""
            lines.append(f"check: {self.check}{state}")
        if self.notes:
            lines.append("notes: " + " | ".join(self.notes[-4:]))
        if self.refused:
            lines.append("refused, don't retry: " + " | ".join(self.refused[-4:]))
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, data: dict) -> "Goal":
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)


class GoalStore:
    """Reads and writes the goal of one session: `.NAME.goal.json` next to `NAME.json`, or in
    memory for a session with no directory."""

    def __init__(self, session):
        self.session = session
        self._memory: Goal | None = None

    def _path(self) -> Path | None:
        directory = getattr(self.session, "directory", None)
        name = getattr(self.session, "name", None)
        if directory is None or not name or not hasattr(self.session, "turn"):
            return None
        return Path(directory) / f".{name}.goal.json"

    def load(self) -> Goal | None:
        path = self._path()
        if path is None:
            return self._memory
        try:
            return Goal.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return None

    def save(self, goal: Goal | None) -> None:
        path = self._path()
        if path is None:
            self._memory = goal
            return
        if goal is None:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(goal.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)


def _criterion_text(item: Any) -> str:
    """A criterion as plain text. Some models send objects ({"id": 1, "c": "..."}) instead of
    strings: keep their words, not Python's repr of the object, which would then be repeated
    in every request and shown to the user."""
    if isinstance(item, dict):
        words = [str(v).strip() for k, v in item.items() if isinstance(v, str) and str(v).strip() and k != "id"]
        return " — ".join(words)
    return str(item).strip()


class GoalTool(Tool):
    """The model's handle on its goal. Only offered in this mode."""

    name = TOOL
    description = (
        "Track the task you're doing. Set `criteria` (and `check`) before changing anything; then "
        "mark criteria met with `done`, keep short `note`s of decisions and failed attempts, or "
        "report `blocked` when only the user can unblock you. Returns the checklist."
    )
    parameters = {
        "type": "object",
        "properties": {
            "criteria": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Checkable acceptance criteria for the whole request (replaces the list).",
            },
            "check": {"type": "string", "description": "One shell command whose success proves the work."},
            "done": {"type": "array", "items": {"type": "integer"}, "description": "Criterion numbers now met."},
            "note": {"type": "string", "description": "A decision, finding or failed approach worth keeping."},
            "blocked": {"type": "string", "description": "Why you can't go on without the user."},
        },
    }

    def __init__(self, store: GoalStore):
        self.store = store
        self.request = ""
        self.touched = False  # set on each call, read by the agent to count progress

    def run(self, **kwargs: Any) -> str:
        goal = self.store.load() or Goal(request=self.request)
        criteria = kwargs.get("criteria")
        if isinstance(criteria, str):
            criteria = [line.strip("-* \t") for line in criteria.splitlines() if line.strip()]
        changed = False
        if criteria:
            fresh = [text for text in map(_criterion_text, criteria) if text][:12]
            if fresh != goal.criteria:
                # Restating the same list isn't progress (small models do it every few steps).
                goal.criteria, goal.done, goal.check_result = fresh, [], ""
                changed = True
            goal.finished = False
        check = kwargs.get("check")
        if isinstance(check, str) and check.strip():
            if check.strip() != goal.check:
                goal.check_result = ""
            goal.check = check.strip()
        done = kwargs.get("done")
        if isinstance(done, (int, str)):
            done = [done]
        newly = []
        for item in done or []:
            try:
                n = int(item)
            except (TypeError, ValueError):
                continue
            if 1 <= n <= len(goal.criteria) and n not in goal.done:
                goal.done.append(n)
                newly.append(n)
        goal.done.sort()
        note = kwargs.get("note")
        if isinstance(note, str) and note.strip() and note.strip()[:300] not in goal.notes:
            goal.notes = (goal.notes + [note.strip()[:300]])[-12:]
        blocked = kwargs.get("blocked")
        newly_blocked = False
        if isinstance(blocked, str) and blocked.strip():
            newly_blocked = not goal.blocked
            goal.blocked = blocked.strip()[:500]
        if not goal.criteria and not goal.blocked:
            self.store.save(goal)
            return "Error: no criteria yet. Call goal with criteria=[...] first."
        self.touched = bool(newly or changed or newly_blocked)
        self.store.save(goal)
        left = goal.open_criteria()
        tail = (
            "Blocked: now tell the user what's done and what's missing."
            if goal.blocked
            else f"Open: {', '.join(map(str, left))}." if left else "All criteria met."
        )
        return f"{goal.summary()}\n{tail}"


class OutOfTime(Exception):
    """The time limit passed while the model was still answering."""


@dataclass
class Limits:
    steps: int = DEFAULT_STEPS
    minutes: float | None = DEFAULT_MINUTES
    cost: float | None = None

    @classmethod
    def resolve(cls, saved: dict | None = None, steps=None, minutes=None, cost=None) -> "Limits":
        """Flags win over ~/.quark/config.json "momentum", which wins over the defaults."""
        if saved is None:
            from . import config

            saved = config.load_saved_config()
        settings = saved.get(MODE) if isinstance(saved, dict) else None
        settings = settings if isinstance(settings, dict) else {}

        def pick(flag, key, default):
            value = flag if flag is not None else settings.get(key, default)
            return value

        limits = cls(
            steps=int(pick(steps, "steps", DEFAULT_STEPS) or DEFAULT_STEPS),
            minutes=pick(minutes, "minutes", DEFAULT_MINUTES),
            cost=pick(cost, "cost", None),
        )
        limits.minutes = float(limits.minutes) if limits.minutes else None
        limits.cost = float(limits.cost) if limits.cost else None
        return limits


# Directories never looked at when telling whether the workspace changed on disk.
_FINGERPRINT_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox"}
FINGERPRINT_MAX_FILES = 5000


def workspace_fingerprint(root: Path | None) -> dict[str, tuple[int, int]] | None:
    """Size and modification time of every file under `root`, to notice changes made by shell
    commands (sed, a script, git apply), which the edit tools never see. None when there is no
    root or it has too many files to walk on every turn."""
    if root is None:
        return None
    files: dict[str, tuple[int, int]] = {}
    try:
        for directory, subdirs, names in os.walk(root):
            subdirs[:] = [d for d in subdirs if d not in _FINGERPRINT_SKIP]
            for name in names:
                path = os.path.join(directory, name)
                try:
                    info = os.stat(path)
                except OSError:
                    continue
                files[path] = (info.st_size, info.st_mtime_ns)
                if len(files) > FINGERPRINT_MAX_FILES:
                    return None
    except OSError:
        return None
    return files


class Run:
    """The bookkeeping of one turn in this mode: what decides whether a reply may end it."""

    def __init__(self, store: GoalStore, limits: Limits, cost_now, root: Path | None = None):
        self.store = store
        self.root = root
        # The workspace as it was when the turn started, so a change made with run_shell counts.
        self.baseline = workspace_fingerprint(root)
        self.last_seen = self.baseline  # after the last tool call, to see what a command changed
        self.limits = limits
        self.started = time.monotonic()
        self._cost_now = cost_now
        self.cost_start = cost_now() or 0.0
        self.steps = 0
        self.idle_steps = 0  # model requests since the last progress
        self.idle_nudges = 0  # nudges since the last progress
        self.reassessed = False
        self.checks = 0
        self.nudged_for_criteria = False
        # Files changed since the check last passed: the check has to run again before the end.
        self.dirty = False
        self.changes = 0  # file changes that succeeded in this turn
        self.attempts = 0  # calls that tried to change files, whatever came of them
        self.challenged_block = False
        self.stop_reason: str | None = None
        self.expired = False

    def changed_on_disk(self) -> bool:
        """Whether any file in the workspace differs from the start of the turn."""
        if self.baseline is None:
            return False
        now = workspace_fingerprint(self.root)
        return now is not None and now != self.baseline

    # -- progress -----------------------------------------------------------------------

    def progress(self) -> None:
        self.idle_steps = 0
        self.idle_nudges = 0
        self.reassessed = False

    def after_tool(self, name: str, arguments: Any, output: str, goal_tool: "GoalTool | None") -> None:
        """Bookkeeping after each tool call the model made."""
        from .agent import STATE_CHANGING_TOOLS  # noqa: PLC0415 - agent imports this module

        if name in STATE_CHANGING_TOOLS:
            self.attempts += 1
        if refused(output):
            self.note_refusal(call_key(name, arguments))
        elif name == "run_shell" and isinstance(arguments, dict):
            goal = self.store.load()
            command = str(arguments.get("command") or "").strip()
            if goal is not None and goal.check and command == goal.check:
                # The model ran the check itself: that result counts, Quark needn't repeat it.
                goal.check_result = "passed" if check_passed(output) else "failed"
                self.store.save(goal)
                self.dirty = False
            else:
                self.dirty = True  # a command can change files the edit tools never saw
            if self._disk_changed():
                # Edits made with sed, a script or `git apply` are progress like edit_file's:
                # without this, a model fixing files from the shell was stopped as stuck.
                self._count_change()
        elif name in STATE_CHANGING_TOOLS and not output.startswith("Error"):
            self.dirty = True
            self._disk_changed()  # this change is counted here, not again after the next command
            self._count_change()
        elif name == TOOL and goal_tool is not None and goal_tool.touched:
            goal_tool.touched = False
            self.progress()

    def _disk_changed(self) -> bool:
        """Whether files changed since the last tool call (and remember how they are now)."""
        if self.root is None:
            return False
        now = workspace_fingerprint(self.root)
        changed = now is not None and self.last_seen is not None and now != self.last_seen
        self.last_seen = now
        return changed

    def _count_change(self) -> None:
        self.changes += 1
        goal = self.store.load()
        if goal is not None:
            goal.changes += 1
            self.store.save(goal)
        self.progress()

    def stuck(self, repeating: bool) -> str | None:
        """"nudge" the first time the model loops or goes STALL_STEPS steps with nothing done,
        "stop" if it does again after that nudge, else None."""
        if not repeating and self.idle_steps < STALL_STEPS:
            return None
        if not self.reassessed:
            self.reassessed = True
            self.idle_steps = 0
            return "nudge"
        return "stop"

    def note_refusal(self, key: str) -> None:
        goal = self.store.load()
        if goal is not None and key not in goal.refused:
            goal.refused = (goal.refused + [key])[-12:]
            self.store.save(goal)

    def already_refused(self, key: str) -> bool:
        goal = self.store.load()
        return goal is not None and key in goal.refused

    # -- limits -------------------------------------------------------------------------

    def limit_reached(self) -> str | None:
        if self.steps >= self.limits.steps:
            return f"the step limit ({self.limits.steps})"
        if self.limits.minutes and time.monotonic() - self.started >= self.limits.minutes * 60:
            return f"the time limit ({self.limits.minutes:g} min)"
        if self.limits.cost:
            now = self._cost_now()
            if now is not None and now - self.cost_start >= self.limits.cost:
                return f"the cost limit (${self.limits.cost:g})"
        return None

    def out_of_time(self) -> bool:
        """Checked while a request runs; once true, the request's stream is dropped."""
        if self.limits.minutes and time.monotonic() - self.started >= self.limits.minutes * 60:
            self.expired = True
        return self.expired

    def elapsed(self) -> str:
        seconds = int(time.monotonic() - self.started)
        return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"

    # -- the end of a turn --------------------------------------------------------------

    def report(self, reason: str | None = None) -> str:
        """One line Quark adds under the final answer: what is actually known, not claimed."""
        goal = self.store.load()
        parts = []
        if goal is not None and goal.criteria:
            parts.append(f"{len(goal.done)}/{len(goal.criteria)} criteria met")
            if goal.check:
                parts.append(f"check `{goal.check}` {goal.check_result or 'not run'}")
            if goal.blocked:
                parts.append("blocked")
        parts.append(f"{self.steps} steps, {self.elapsed()}")
        line = f"— {NAME}: " + " · ".join(parts)
        if reason:
            line += f" · stopped: {reason}"
        return line


def mode_name(mode: str) -> str:
    return NAME if mode == MODE else mode.capitalize()


def mode_line(mode: str) -> str:
    """What a front end says after switching mode."""
    if mode == MODE:
        return f"{NAME} mode: Quark keeps working until its criteria hold and the check passes."
    return f"{mode.capitalize()} mode."


def limits_from_args(args) -> "Limits | None":
    """The limits from the flags and the config; None if the config's are unusable (the agent
    then falls back to the defaults and says why on the first Momentum turn)."""
    try:
        return Limits.resolve(
            steps=getattr(args, "momentum_steps", None),
            minutes=getattr(args, "momentum_minutes", None),
            cost=getattr(args, "momentum_cost", None),
        )
    except (TypeError, ValueError):
        return None
