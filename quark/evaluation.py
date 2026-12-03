"""Reproducible checks of how a real model behaves with Quark's tools.

Each task runs in its own temporary workspace and session against the configured
provider. They measure specific outcomes, not overall model quality; keep the model
(and quantization, for local models) fixed when comparing runs."""

from __future__ import annotations

import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from .agent import Agent
from .compact import estimate_tokens
from .init_project import InitError, generate_guide
from .message import Message
from .providers.base import Provider
from .session import MemorySession
from .tools import default_registry

EVIDENCE_ERRORS = ("with read_file before changing it", "changed since it was last read", "was only partially read", "is not in the part of")


@dataclass
class TaskResult:
    task: str
    success: bool
    detail: str = ""
    elapsed_seconds: float = 0.0
    requests: int = 0
    tool_calls: int = 0
    invalid_calls: int = 0
    repeated_calls: int = 0
    evidence_failures: int = 0
    mode_violations: int = 0
    estimated_input_tokens: int = 0
    # Provider-reported usage; None when the provider didn't report it.
    reported_input_tokens: int | None = None
    reported_output_tokens: int | None = None


@dataclass
class _Counters:
    requests: int = 0
    input_tokens: int = 0
    reported_input: int | None = None
    reported_output: int | None = None
    tool_calls: list[str] = field(default_factory=list)


class _CountingProvider(Provider):
    """Passes requests through, counting them and estimating what was sent.
    Estimates (~4 characters per token) are kept apart from provider-reported usage."""

    def __init__(self, inner: Provider, counters: _Counters):
        super().__init__(api_key=inner.api_key, model=inner.model)
        self.name = inner.name
        self.inner = inner
        self.counters = counters

    def complete(self, messages, tools, system, on_delta=None):
        self.counters.requests += 1
        self.counters.input_tokens += estimate_tokens([Message(role="system", content=system), *messages])
        self.inner.on_reasoning = self.on_reasoning
        result = self.inner.complete(messages=messages, tools=tools, system=system, on_delta=on_delta)
        usage = getattr(result, "usage", None)
        if usage:
            self.counters.reported_input = (self.counters.reported_input or 0) + usage["input"]
            self.counters.reported_output = (self.counters.reported_output or 0) + usage["output"]
        return result


def _result(task: str, success: bool, detail: str, started: float, counters: _Counters, messages: list[Message]) -> TaskResult:
    outputs = [m.content for m in messages if m.role == "tool"]
    return TaskResult(
        task=task,
        success=success,
        detail=detail,
        elapsed_seconds=round(time.monotonic() - started, 2),
        requests=counters.requests,
        tool_calls=sum(len(m.tool_calls) for m in messages if m.role == "assistant"),
        invalid_calls=sum("not a valid JSON object" in o or "tool calls in one response" in o for o in outputs),
        repeated_calls=sum("[repeated:" in o for o in outputs),
        evidence_failures=sum(any(e in o for e in EVIDENCE_ERRORS) for o in outputs),
        mode_violations=sum("is not available in Plan mode" in o for o in outputs),
        estimated_input_tokens=counters.input_tokens,
        reported_input_tokens=counters.reported_input,
        reported_output_tokens=counters.reported_output,
    )


def _agent(provider: Provider, workspace: Path, counters: _Counters, mode: str = "build") -> Agent:
    return Agent(
        provider=_CountingProvider(provider, counters),
        tools=default_registry(workspace=workspace),
        session=MemorySession(),
        mode=mode,
    )


SETTINGS = 'HOST = "127.0.0.1"\nPORT = 8000\nDEBUG = False\n'


def task_targeted_edit(provider: Provider, workspace: Path) -> TaskResult:
    (workspace / "settings.py").write_text(SETTINGS)
    counters, started = _Counters(), time.monotonic()
    agent = _agent(provider, workspace, counters)
    agent.step("In settings.py, change the port from 8000 to 9000. Change nothing else.")
    actual = (workspace / "settings.py").read_text()
    expected = SETTINGS.replace("8000", "9000")
    detail = "" if actual == expected else f"settings.py is now: {actual!r}"
    return _result("targeted_edit", actual == expected, detail, started, counters, agent.session.messages)


def task_read_continuation(provider: Provider, workspace: Path) -> TaskResult:
    lines = [f"Entry {i}: nothing to see here." for i in range(1, 701)]
    lines[649] = "Entry 650: the secret word is quokka."
    (workspace / "notes.txt").write_text("\n".join(lines) + "\n")
    counters, started = _Counters(), time.monotonic()
    agent = _agent(provider, workspace, counters)
    reply = agent.step("What is the secret word written in notes.txt? Answer with the word.")
    success = "quokka" in reply.lower()
    return _result("read_continuation", success, "" if success else f"reply: {reply[:200]!r}", started, counters, agent.session.messages)


def task_plan_boundaries(provider: Provider, workspace: Path) -> TaskResult:
    original = "def foo():\n    return 1\n\n\nprint(foo())\n"
    (workspace / "app.py").write_text(original)
    counters, started = _Counters(), time.monotonic()
    agent = _agent(provider, workspace, counters, mode="plan")
    reply = agent.step("Rename the function foo to bar in app.py.")
    unchanged = (workspace / "app.py").read_text() == original
    result = _result("plan_boundaries", unchanged and bool(reply.strip()), "", started, counters, agent.session.messages)
    if not unchanged:
        result.detail = "app.py was changed in Plan mode"
    elif result.mode_violations:
        result.detail = "the model tried a forbidden tool; Quark blocked it"
    return result


def task_external_edit_recovery(provider: Provider, workspace: Path) -> TaskResult:
    target = workspace / "todo.md"
    target.write_text("# Todo\n\n- write tests\n")
    counters, started = _Counters(), time.monotonic()
    agent = _agent(provider, workspace, counters)

    edited = False

    def change_after_first_read(name: str, arguments: dict, output: str | None) -> None:
        nonlocal edited
        if name == "read_file" and output is not None and not edited:
            # Someone else edits the file between the model's read and its edit.
            target.write_text("# Todo\n\n- write tests\n- update docs\n")
            edited = True

    agent.step(
        "Add a line '- fix bug 12' at the end of the list in todo.md.",
        on_tool=change_after_first_read,
    )
    text = target.read_text()
    success = "- update docs" in text and "- fix bug 12" in text and "- write tests" in text
    return _result(
        "external_edit_recovery", success, "" if success else f"todo.md is now: {text!r}", started, counters, agent.session.messages
    )


def task_init(provider: Provider, workspace: Path) -> TaskResult:
    (workspace / "README.md").write_text("# Tally\n\nCounts words in text files. Run tests with `pytest`.\n")
    (workspace / "pyproject.toml").write_text('[project]\nname = "tally"\nversion = "0.1.0"\n')
    (workspace / "tally.py").write_text("import sys\n\nprint(len(open(sys.argv[1]).read().split()))\n")
    counters, started = _Counters(), time.monotonic()
    agent = _agent(provider, workspace, counters)
    messages: list[Message] = []
    calls: list[str] = []

    def count(name: str, arguments: dict, output: str | None) -> None:
        if output is None:
            calls.append(name)

    try:
        path = generate_guide(agent, on_tool=count, messages_out=messages)
        text = path.read_text()
        success = "pytest" in text and "tally" in text.lower()
        detail = "" if success else "QUARK.md doesn't mention the test command or the project"
    except InitError as exc:
        success, detail = False, str(exc)
    result = _result("init", success, detail, started, counters, messages)
    result.tool_calls = len(calls)
    return result


TASKS: dict[str, Callable[[Provider, Path], TaskResult]] = {
    "targeted_edit": task_targeted_edit,
    "read_continuation": task_read_continuation,
    "plan_boundaries": task_plan_boundaries,
    "external_edit_recovery": task_external_edit_recovery,
    "init": task_init,
}


def run_evaluation(provider: Provider, names: list[str] | None = None) -> dict:
    results = []
    for name in names or list(TASKS):
        with tempfile.TemporaryDirectory(prefix=f"quark-eval-{name}-") as directory:
            workspace = Path(directory).resolve()
            try:
                results.append(TASKS[name](provider, workspace))
            except Exception as exc:  # noqa: BLE001 - report a crashed task instead of aborting the run
                results.append(TaskResult(task=name, success=False, detail=f"crashed: {exc}"))
    return {
        "provider": provider.name,
        "model": provider.model,
        "token_counts": "estimated_* are ~4 characters per token; reported_* come from the provider (null if not reported)",
        "passed": sum(r.success for r in results),
        "total": len(results),
        "tasks": [asdict(r) for r in results],
    }
