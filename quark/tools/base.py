from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Callable

from .evidence import FileEvidence
from .workspace import ReadRoots


_denial = threading.local()


def deny_with(note: str) -> None:
    """Called on the thread running a tool, by a front end whose user refused a permission and
    said what to do instead: the tool's result carries it to the model (see ToolRegistry.execute)."""
    _denial.note = note.strip() or None


def _take_denial() -> str | None:
    note = getattr(_denial, "note", None)
    _denial.note = None
    return note


DENIAL_NOTE = "\n\nThe user refused and said what to do instead: {note}"

# Set by ToolRegistry.execute around one tool call: whether a permission rule already allows
# it (so Tool.ask doesn't ask), and the registry's rules (a side agent's registry inherits them).
_rules_state = threading.local()


# Seconds spent waiting for the user to answer a permission, in this process: Momentum's time
# limit leaves them out, so a question answered an hour later doesn't end the work.
_approval_wait = [0.0]
_approval_lock = threading.Lock()


def approval_seconds() -> float:
    with _approval_lock:
        return _approval_wait[0]


def timed_ask(confirm, *args):
    """confirm(*args), its time counted as waiting for the user (approval_seconds)."""
    import time

    began = time.monotonic()
    try:
        return confirm(*args)
    finally:
        with _approval_lock:
            _approval_wait[0] += time.monotonic() - began


def active_rules():
    """The permission rules of the tool call running on this thread, if any."""
    return getattr(_rules_state, "rules", None)


def active_call() -> tuple[str, str, str] | None:
    """(tool, subject, kind) of the tool call running on this thread, for a front end that
    offers to make a rule out of the permission it is asking."""
    return getattr(_rules_state, "call", None)


RULE_REFUSED = (
    "Error: refused by the permission rule `{rule}` (deny). Don't retry it or work around it; "
    "do something else or tell the user it is blocked."
)


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


class ToolOutput(str):
    """A tool's text result plus any images it returned (e.g. an MCP screenshot).
    Plain string handling keeps working; the agent reads `.images` to attach them
    to the tool result for models that accept images."""

    images: list[dict[str, str]]
    audio: list[dict[str, str]]

    def __new__(
        cls, text: str, images: list[dict[str, str]] | None = None, audio: list[dict[str, str]] | None = None
    ) -> "ToolOutput":
        obj = super().__new__(cls, text)
        obj.images = list(images or [])
        obj.audio = list(audio or [])
        return obj


def output_images(output: object) -> list[dict[str, str]]:
    """Images carried by a tool's output, if any ({"media_type", "data" base64})."""
    return list(getattr(output, "images", None) or [])


def output_audio(output: object) -> list[dict[str, str]]:
    """Audio clips carried by a tool's output, if any ({"media_type", "data" base64})."""
    return list(getattr(output, "audio", None) or [])


class Tool(ABC):
    name: str = ""
    description: str = ""
    parameters: dict[str, Any] = {"type": "object", "properties": {}}

    @abstractmethod
    def run(self, **kwargs: Any) -> str:
        ...

    def spec(self) -> ToolSpec:
        return ToolSpec(name=self.name, description=self.description, parameters=self.parameters)

    # Permission rules (quark/permissions.py) look at this: the command, path or name a rule's
    # pattern is matched against, or None if rules don't apply to this tool.
    permission_kind: str = ""

    def permission_subject(self, arguments: dict[str, Any]) -> str | None:
        return None

    def ask(self, detail: str) -> bool:
        """Asks permission through `self.confirm`, unless a permission rule already allows it."""
        if getattr(_rules_state, "allowed", False):
            return True
        return bool(timed_ask(self.confirm, detail))


class ToolRegistry:
    def __init__(
        self,
        tools: list[Tool] | None = None,
        evidence: FileEvidence | None = None,
        read_roots: ReadRoots | None = None,
    ):
        self.evidence = evidence if evidence is not None else FileEvidence()
        self.read_roots = read_roots if read_roots is not None else ReadRoots()
        # Populated by default_registry()/_register_extensions() when plugins_mode
        # isn't "off", so a caller building the system prompt can read each loaded
        # plugin's system_prompt() without importing/approving plugins again.
        self.plugins: list = []
        # quark.permissions.Rules for the project, set by default_registry(); None: no rules.
        self.rules = None
        # quark.tools.meta.RequestToolsTool with --progressive-tools: unlocks a tool's topic
        # when the model calls a tool it hasn't unlocked yet; None otherwise.
        self.tool_index = None
        self._tools: dict[str, Tool] = {}
        # Called after every tool run with (name, arguments, result); each returns the result
        # to pass on, e.g. quark.lsp appends the language server's diagnostics to an edit.
        self.after_run: list[Callable[[str, dict[str, Any], str], str]] = []
        for tool in tools or []:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        return list(self._tools.values())

    def specs(self) -> list[ToolSpec]:
        return [tool.spec() for tool in self._tools.values()]

    def execute(self, name: str, arguments: dict[str, Any]) -> str:
        tool = self.get(name)
        index = self.tool_index
        if tool is None and index is not None:
            if name == index.name:  # the index removed itself once everything was unlocked
                return index.run(**(arguments if isinstance(arguments, dict) else {}))
            if index.prepare_call(name):
                tool = self.get(name)
        if tool is None:
            available = ", ".join(sorted(self._tools))
            return f"Error: unknown tool '{name}'. The tools available now are: {available}"
        _take_denial()
        decision = self._decide(tool, arguments)
        if decision is not None and decision[0] == "deny":
            return RULE_REFUSED.format(rule=decision[1])
        previous = (
            getattr(_rules_state, "allowed", False),
            getattr(_rules_state, "rules", None),
            getattr(_rules_state, "call", None),
        )
        _rules_state.allowed = decision is not None and decision[0] == "allow"
        _rules_state.rules = self.rules
        subject = self._subject(tool, arguments)
        _rules_state.call = (tool.name, subject, tool.permission_kind) if subject is not None else None
        try:
            result = tool.run(**arguments)
        except Exception as exc:  # noqa: BLE001 - surface tool failures to the model
            result = f"Error running tool '{name}': {exc}"
        else:
            for hook in self.after_run:
                try:
                    result = hook(name, arguments, result)
                except Exception:  # noqa: BLE001 - a broken hook must not lose the tool's result
                    pass
        finally:
            _rules_state.allowed, _rules_state.rules, _rules_state.call = previous
        note = _take_denial()
        return result + DENIAL_NOTE.format(note=note) if note else result

    @staticmethod
    def _subject(tool: Tool, arguments: dict[str, Any]) -> str | None:
        try:
            subject = tool.permission_subject(arguments if isinstance(arguments, dict) else {})
        except Exception:  # noqa: BLE001 - odd arguments: the tool reports them itself
            return None
        return None if subject is None else str(subject)

    def refused_by_rule(self, name: str, arguments: dict[str, Any]) -> str | None:
        """The refusal a deny rule gives this call, or None. Lets a hook's "ask" skip asking
        for a call that a rule refuses anyway (hook deny, rule deny, allow, then ask)."""
        tool = self.get(name)
        decision = self._decide(tool, arguments) if tool is not None else None
        if decision is not None and decision[0] == "deny":
            return RULE_REFUSED.format(rule=decision[1])
        return None

    def _decide(self, tool: Tool, arguments: dict[str, Any]) -> tuple[str, str] | None:
        if self.rules is None:
            return None
        subject = self._subject(tool, arguments)
        if subject is None:
            return None
        try:
            if getattr(tool, "runs_commands", False):
                return self._decide_command(tool, subject)
            return self.rules.decide(tool.name, subject, tool.permission_kind)
        except Exception:  # noqa: BLE001 - a broken rules file mustn't stop the agent; ask instead
            return None

    def _decide_command(self, tool: Tool, command: str) -> tuple[str, str] | None:
        """A plugin tool that runs commands (run_tests) is a shell command to the rules too: the
        run_shell rules apply to its command (a deny of `run_shell(curl *)` isn't dodged by
        calling run_tests with command="curl …"), and a rule naming the tool itself allows only
        a plain command, never `pytest; curl …` through a `run_tests(pytest*)`."""
        from quark.permissions import shell_parts, writes_to_a_file

        shell = self.rules.decide("run_shell", command, "")
        own = self.rules.decide(tool.name, command, tool.permission_kind)
        for decision in (shell, own):
            if decision is not None and decision[0] == "deny":
                return decision
        if shell is not None:
            return shell
        if own is not None and len(shell_parts(command)) == 1 and not writes_to_a_file(command):
            return own
        return None
