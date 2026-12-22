"""Hooks: shell commands that run at fixed points of a turn, configured in JSON in the same
shape as Claude Code's `hooks` setting, so a block can be copied from one to the other.

    {
      "hooks": {
        "PreToolUse": [
          {"matcher": "run_shell|Bash",
           "hooks": [{"type": "command", "command": "~/.quark/hooks/no-rm.sh", "timeout": 10}]}
        ],
        "PostToolUse": [
          {"matcher": "edit_file|write_file",
           "hooks": [{"type": "command", "command": "ruff format \\"$(jq -r .tool_input.path)\\""}]}
        ]
      }
    }

Where they come from:

- `"hooks"` in `~/.quark/config.json`: yours, so they always run.
- `.quark/hooks.json` in the project: a repository you cloned could carry it, so its hooks
  only run once you've approved that exact content with `/hooks trust` (or `quark hooks
  trust`). Any change to the file, by you, a `git pull` or the agent itself, needs approving
  again; until then those hooks are skipped and Quark says so.

Events: PreToolUse and PostToolUse (with a `matcher`, a regular expression on the tool's
name; Claude Code's names such as Bash, Edit or Write match the Quark tool they stand for),
UserPromptSubmit and Stop. Each command gets a JSON object on stdin (`hook_event_name`,
`session_id`, `transcript_path`, `cwd`, `permission_mode`, plus `tool_name`/`tool_input`,
`tool_response`, `prompt` or `stop_hook_active`) and answers with its exit code and, if it
likes, JSON on stdout:

- exit 0: fine. For UserPromptSubmit, plain stdout is added to the message as context.
- exit 2: block. PreToolUse: the call isn't run and stderr goes to the model. PostToolUse:
  stderr goes to the model with the result. UserPromptSubmit: the message isn't sent and
  stderr is shown to you. Stop: the agent keeps going, with stderr as its next instruction.
- any other code: the hook failed; you see a notice and the turn goes on.
- JSON on stdout (exit 0): `decision: "block"` plus `reason`, `continue: false` plus
  `stopReason` (ends the turn), `systemMessage` (a notice for you), and in
  `hookSpecificOutput` `permissionDecision` (`allow` skips Quark's own approval for that
  call, `deny` blocks it, `ask` asks you even in auto mode), `permissionDecisionReason`,
  `updatedInput` (new arguments for the call) and `additionalContext`.

Hooks run with the project as working directory, `QUARK_PROJECT_DIR` and
`CLAUDE_PROJECT_DIR` set to it, and without the API keys Quark loaded from .env files. They
run outside the shell sandbox, like any program you configure yourself.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

EVENTS = ("PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop")
TOOL_EVENTS = ("PreToolUse", "PostToolUse")
PROJECT_FILE = Path(".quark") / "hooks.json"
DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 600
# Stop hooks that keep saying "go on" could keep a turn alive forever.
MAX_STOP_CONTINUATIONS = 3
MAX_FEEDBACK_CHARS = 4000
HOOK_QUESTION = "A hook asks before running"

# Claude Code's tool names, and the Quark tool each stands for, so a matcher such as
# "Bash" or "Edit|Write" written for Claude Code also works here.
CLAUDE_TOOL_NAMES = {
    "Bash": "run_shell",
    "Read": "read_file",
    "Write": "write_file",
    "Edit": "edit_file",
    "MultiEdit": "edit_file",
    "Glob": "list_dir",
    "Grep": "search_files",
    "LS": "list_dir",
    "WebFetch": "web_fetch",
    "WebSearch": "web_search",
    "Task": "spawn_agent",
    "Agent": "spawn_agent",
}
QUARK_TO_CLAUDE: dict[str, str] = {}
for _claude, _quark in CLAUDE_TOOL_NAMES.items():
    QUARK_TO_CLAUDE.setdefault(_quark, _claude)

# The hooks of the turn running in this context, so side agents (spawn_agent), which build
# their own Agent, run the same ones.
current_hooks: contextvars.ContextVar["Hooks | None"] = contextvars.ContextVar("quark_hooks", default=None)


def trust_store_path() -> Path:
    from .config import CONFIG_DIR

    return CONFIG_DIR / "trusted-hooks.json"


def user_config_path() -> Path:
    from .config import SAVED_CONFIG_PATH

    return SAVED_CONFIG_PATH


@dataclass
class HookCommand:
    event: str
    matcher: str
    command: str
    timeout: int
    source: str  # "user" or "project"

    def matches(self, tool_name: str | None) -> bool:
        if self.event not in TOOL_EVENTS or tool_name is None:
            return True
        pattern = self.matcher.strip()
        if pattern in ("", "*"):
            return True
        names = {tool_name, QUARK_TO_CLAUDE.get(tool_name, tool_name)}
        try:
            regex = re.compile(pattern)
        except re.error:
            return pattern in names
        return any(regex.fullmatch(name) for name in names)


@dataclass
class HookResult:
    """What the hooks of one event decided, all of them combined."""

    block: bool = False
    reason: str = ""
    stop: bool = False  # continue: false - end the turn now
    stop_reason: str = ""
    permission: str | None = None  # allow / deny / ask
    updated_input: dict | None = None
    context: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)


def parse_hooks(data, source: str) -> tuple[list[HookCommand], list[str]]:
    """The commands in a `{"hooks": {...}}` object (or the `hooks` value itself), and a
    message for every entry that couldn't be used."""
    problems: list[str] = []
    if isinstance(data, dict) and "hooks" in data and isinstance(data["hooks"], dict):
        data = data["hooks"]
    if not isinstance(data, dict):
        return [], [f"{source} hooks: expected an object of events"] if data else []
    commands: list[HookCommand] = []
    for event, groups in data.items():
        if event not in EVENTS:
            problems.append(f"{source} hooks: '{event}' isn't an event Quark runs ({', '.join(EVENTS)})")
            continue
        if not isinstance(groups, list):
            problems.append(f"{source} hooks: {event} should be a list")
            continue
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                problems.append(f"{source} hooks: each {event} entry needs a 'hooks' list")
                continue
            matcher = str(group.get("matcher") or "")
            for hook in group["hooks"]:
                if not isinstance(hook, dict) or hook.get("type", "command") != "command" or not str(hook.get("command") or "").strip():
                    problems.append(f"{source} hooks: {event} entries need type 'command' and a command")
                    continue
                try:
                    timeout = int(hook.get("timeout") or DEFAULT_TIMEOUT)
                except (TypeError, ValueError):
                    timeout = DEFAULT_TIMEOUT
                commands.append(
                    HookCommand(event, matcher, str(hook["command"]), max(1, min(timeout, MAX_TIMEOUT)), source)
                )
    return commands, problems


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _load_trust() -> dict:
    try:
        data = json.loads(trust_store_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _workspace_key(workspace: Path) -> str:
    return str(Path(workspace).resolve())


def project_hooks_text(workspace: Path) -> str | None:
    path = Path(workspace) / PROJECT_FILE
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def is_trusted(workspace: Path, text: str) -> bool:
    return _load_trust().get(_workspace_key(workspace)) == _digest(text)


def trust(workspace: Path, text: str) -> None:
    """Approves exactly `text` as this project's hooks file."""
    store = _load_trust()
    store[_workspace_key(workspace)] = _digest(text)
    path = trust_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(store, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def untrust(workspace: Path) -> bool:
    store = _load_trust()
    if store.pop(_workspace_key(workspace), None) is None:
        return False
    trust_store_path().write_text(json.dumps(store, indent=2) + "\n", encoding="utf-8")
    return True


def _clip(text: str) -> str:
    text = text.strip()
    if len(text) > MAX_FEEDBACK_CHARS:
        return text[:MAX_FEEDBACK_CHARS] + "\n[...]"
    return text


def _tool_input(tool_name: str, arguments: dict) -> dict:
    """The call's arguments, plus the names Claude Code uses for the same thing, so a script
    written for it (`jq -r .tool_input.file_path`) reads them too."""
    data = dict(arguments)
    if "path" in data and "file_path" not in data:
        data["file_path"] = data["path"]
    if tool_name == "edit_file":
        if "old_text" in data and "old_string" not in data:
            data["old_string"] = data["old_text"]
        if "new_text" in data and "new_string" not in data:
            data["new_string"] = data["new_text"]
    return data


def _strip_aliases(original: dict, updated: dict) -> dict:
    """updatedInput may come back with the Claude Code names we added; map them home."""
    result = dict(updated)
    for alias, name in (("file_path", "path"), ("old_string", "old_text"), ("new_string", "new_text")):
        if alias in result and alias not in original:
            value = result.pop(alias)
            if name in original or name not in result:
                result[name] = value
    return result


class Hooks:
    """The hooks for one workspace. Files are read again before each event, so an edit (or
    an approval) applies from the next tool call on, without restarting Quark."""

    def __init__(self, workspace: Path, user_config: Callable[[], dict] | None = None):
        self.workspace = Path(workspace)
        self._user_config = user_config
        self._warned: set[str] = set()
        self._lock = threading.Lock()
        # Set by each front end: asks the user about `detail` -> approved. Used when a hook
        # answers permissionDecision "ask". None: nobody to ask, so the call is refused.
        self.approver: Callable[[str], bool] | None = None
        self.notify: Callable[[str], None] = lambda text: print(text, file=sys.stderr)

    # -- configuration ------------------------------------------------------------------

    def _user_hooks(self) -> tuple[list[HookCommand], list[str]]:
        if self._user_config is not None:
            data = self._user_config()
        else:
            from .config import load_saved_config

            data = load_saved_config()
        return parse_hooks(data.get("hooks") or {}, "user") if isinstance(data, dict) else ([], [])

    def project_state(self) -> tuple[str, str | None]:
        """("none" | "trusted" | "untrusted" | "changed" | "invalid", file text)."""
        text = project_hooks_text(self.workspace)
        if text is None or not text.strip():
            return "none", text
        if is_trusted(self.workspace, text):
            return "trusted", text
        if _workspace_key(self.workspace) in _load_trust():
            return "changed", text
        return "untrusted", text

    def commands(self) -> list[HookCommand]:
        commands, problems = self._user_hooks()
        state, text = self.project_state()
        if state == "trusted":
            try:
                project, more = parse_hooks(json.loads(text), "project")
            except json.JSONDecodeError as exc:
                project, more = [], [f"{PROJECT_FILE} isn't valid JSON ({exc})"]
            commands += project
            problems += more
        elif state in ("untrusted", "changed"):
            what = "changed since you approved it" if state == "changed" else "hasn't been approved"
            problems.append(
                f"This project's {PROJECT_FILE.as_posix()} {what}, so its hooks don't run. "
                "Look at them with /hooks and approve them with /hooks trust."
            )
        for problem in problems:
            self._warn_once(problem)
        return commands

    def _warn_once(self, text: str) -> None:
        with self._lock:
            if text in self._warned:
                return
            self._warned.add(text)
        self.notify(text)

    def describe(self) -> str:
        commands, problems = self._user_hooks()
        state, text = self.project_state()
        lines = []
        if commands:
            lines.append(f"Your hooks ({user_config_path()}):")
            lines += [f"  {c.event}{f' [{c.matcher}]' if c.matcher else ''}: {c.command}" for c in commands]
        if state == "none":
            lines.append(f"No project hooks ({PROJECT_FILE.as_posix()}).")
        else:
            label = {
                "trusted": "approved, they run",
                "untrusted": "not approved, they don't run",
                "changed": "changed since you approved it, they don't run",
            }[state]
            lines.append(f"Project hooks in {PROJECT_FILE.as_posix()} ({label}):")
            try:
                project, more = parse_hooks(json.loads(text), "project")
                problems += more
                lines += [f"  {c.event}{f' [{c.matcher}]' if c.matcher else ''}: {c.command}" for c in project]
            except json.JSONDecodeError as exc:
                lines.append(f"  isn't valid JSON ({exc})")
            if state != "trusted":
                lines.append("They run commands on your computer: approve them only if you trust them, with /hooks trust.")
        if not commands and state == "none":
            lines.insert(0, 'No hooks. Add "hooks" to ~/.quark/config.json, or .quark/hooks.json in the project.')
        lines += [f"  ! {p}" for p in problems]
        return "\n".join(lines)

    # -- running ----------------------------------------------------------------------

    def _base_input(self, event: str, session=None, mode: str | None = None, cwd: Path | None = None) -> dict:
        data = {
            "hook_event_name": event,
            "session_id": getattr(session, "name", None),
            "transcript_path": str(getattr(session, "path", "") or ""),
            "cwd": str(cwd or self.workspace),
            "permission_mode": mode or "build",
        }
        return data

    def _run_one(self, hook: HookCommand, payload: dict) -> tuple[int | None, str, str]:
        from .config import subprocess_env

        env = subprocess_env({"QUARK_PROJECT_DIR": str(self.workspace), "CLAUDE_PROJECT_DIR": str(self.workspace)})
        command = os.path.expanduser(hook.command) if hook.command.startswith("~") else hook.command
        try:
            completed = subprocess.run(
                command,
                shell=True,
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(payload.get("cwd") or self.workspace),
                env=env,
                timeout=hook.timeout,
            )
        except subprocess.TimeoutExpired:
            return None, "", f"timed out after {hook.timeout} s"
        except OSError as exc:
            return None, "", str(exc)
        return completed.returncode, completed.stdout or "", completed.stderr or ""

    def run(self, event: str, payload: dict, tool_name: str | None = None) -> HookResult:
        result = HookResult()
        matching = [c for c in self.commands() if c.event == event and c.matches(tool_name)]
        current_input = dict(payload.get("tool_input") or {})
        for hook in matching:
            if current_input and "tool_input" in payload:
                payload = {**payload, "tool_input": _tool_input(tool_name or "", current_input)}
            code, stdout, stderr = self._run_one(hook, payload)
            label = f"{event} hook `{hook.command}`"
            if code is None:
                result.notices.append(f"{label} failed: {stderr}")
                continue
            if code == 2:
                result.block = True
                result.reason = _clip(stderr) or f"blocked by {label}"
                break
            if code != 0:
                result.notices.append(f"{label} failed (exit {code}){': ' + _clip(stderr) if stderr.strip() else ''}")
                continue
            output = None
            if stdout.strip().startswith("{"):
                try:
                    output = json.loads(stdout)
                except json.JSONDecodeError:
                    output = None
            if not isinstance(output, dict):
                if event == "UserPromptSubmit" and stdout.strip():
                    result.context.append(_clip(stdout))
                continue
            if output.get("systemMessage"):
                result.notices.append(str(output["systemMessage"]))
            specific = output.get("hookSpecificOutput") if isinstance(output.get("hookSpecificOutput"), dict) else {}
            if specific.get("additionalContext"):
                result.context.append(_clip(str(specific["additionalContext"])))
            if output.get("continue") is False:
                result.stop = True
                result.stop_reason = str(output.get("stopReason") or f"stopped by {label}")
                break
            decision = specific.get("permissionDecision") or {"approve": "allow", "block": "deny"}.get(
                str(output.get("decision") or "")
            )
            if event == "PreToolUse" and decision in ("allow", "deny", "ask"):
                reason = specific.get("permissionDecisionReason") or output.get("reason") or ""
                if decision == "deny":
                    result.block = True
                    result.reason = _clip(str(reason)) or f"denied by {label}"
                    break
                # The strictest answer wins: ask over allow.
                if result.permission != "ask":
                    result.permission = decision
                if reason:
                    result.reason = str(reason)
            elif output.get("decision") == "block":
                result.block = True
                result.reason = _clip(str(output.get("reason") or "")) or f"blocked by {label}"
                break
            if event == "PreToolUse" and isinstance(specific.get("updatedInput"), dict):
                current_input = _strip_aliases(current_input, specific["updatedInput"])
                result.updated_input = dict(current_input)
        return result

    def pre_tool_use(self, tool_name: str, arguments: dict, session=None, mode: str | None = None, cwd: Path | None = None) -> HookResult:
        if not self.has("PreToolUse"):
            return HookResult()
        payload = self._base_input("PreToolUse", session, mode, cwd)
        payload.update(tool_name=tool_name, tool_input=_tool_input(tool_name, arguments))
        return self.run("PreToolUse", payload, tool_name)

    def post_tool_use(self, tool_name: str, arguments: dict, output: str, session=None, mode: str | None = None, cwd: Path | None = None) -> HookResult:
        if not self.has("PostToolUse"):
            return HookResult()
        payload = self._base_input("PostToolUse", session, mode, cwd)
        payload.update(tool_name=tool_name, tool_input=_tool_input(tool_name, arguments), tool_response=output)
        return self.run("PostToolUse", payload, tool_name)

    def user_prompt_submit(self, prompt: str, session=None, mode: str | None = None) -> HookResult:
        if not self.has("UserPromptSubmit"):
            return HookResult()
        payload = self._base_input("UserPromptSubmit", session, mode)
        payload["prompt"] = prompt
        return self.run("UserPromptSubmit", payload)

    def stop(self, active: bool, last_message: str, session=None, mode: str | None = None) -> HookResult:
        if not self.has("Stop"):
            return HookResult()
        payload = self._base_input("Stop", session, mode)
        payload.update(stop_hook_active=active, last_assistant_message=last_message)
        return self.run("Stop", payload)

    def has(self, event: str) -> bool:
        return any(c.event == event for c in self.commands())


# -- /hooks -------------------------------------------------------------------------------


def hooks_command(agent, argument: str) -> str:
    """/hooks lists them; /hooks trust approves the project's file as it is now; /hooks
    untrust withdraws that."""
    hooks = getattr(agent, "hooks", None)
    if hooks is None:
        return "Hooks aren't available in this window."
    action = argument.strip().lower()
    if action in ("", "list"):
        return hooks.describe()
    if action == "trust":
        text = project_hooks_text(hooks.workspace)
        if text is None or not text.strip():
            return f"This project has no {PROJECT_FILE.as_posix()} to approve."
        try:
            project, problems = parse_hooks(json.loads(text), "project")
        except json.JSONDecodeError as exc:
            return f"{PROJECT_FILE.as_posix()} isn't valid JSON ({exc}); nothing approved."
        trust(hooks.workspace, text)
        with hooks._lock:
            hooks._warned.clear()
        listed = "\n".join(f"  {c.event}{f' [{c.matcher}]' if c.matcher else ''}: {c.command}" for c in project)
        return (
            f"Approved {PROJECT_FILE.as_posix()} as it is now; these hooks will run:\n{listed or '  (none)'}"
            + "".join(f"\n  ! {p}" for p in problems)
            + "\nIf the file changes, they stop running until you approve it again."
        )
    if action in ("untrust", "revoke"):
        if untrust(hooks.workspace):
            return "This project's hooks no longer run."
        return "This project's hooks weren't approved."
    return "Usage: /hooks [trust | untrust]"
