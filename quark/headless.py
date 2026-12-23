"""`quark chat --json`: one turn for scripts and CI, every step as one JSON object per line.

    quark chat --json "fix the failing test" | jq -c 'select(.type == "result")'

Each line on stdout is one event with a `type`:

  start       {"session", "provider", "model", "mode", "version"}       once, first
  delta       {"text"}                      a piece of the reply as it streams
  reasoning   {"text"}                      a piece of the model's thinking, if it shows it
  tool_start  {"id", "name", "arguments", "label"}
  tool_end    {"id", "name", "output", "error"}
  approval    {"question", "detail", "approved": false, "hint"}  nobody to ask: rejected
  notice      {"text"}                      a duo handover, a context warning…
  result      {"text", "error", "session", "usage", "models", "cost", "tool_calls", "duration_ms"}  once, last
  error       {"message"}                   the turn failed before it could finish (exit code 1)

The event names are the ones `quark serve` uses, so a parser written for one reads the other.
Only events reach stdout: anything else that prints (a plugin, an MCP server, a child process)
is sent to stderr, so the stream always parses. There is nobody to approve anything, so a step
that would ask is rejected and the `approval` event names the flag that allows it (for example
`--shell-mode auto`); the model is told and carries on without it.
"""

from __future__ import annotations

import functools
import json
import os
import sys
import time
from typing import Any, Callable, TextIO

from . import __version__
from .agent import Agent

# The flag that lets each kind of step run without asking (as stdin_approver names them).
AUTO_FLAGS = {
    "Run shell command?": "--shell-mode auto",
    "Change this file?": "--edit-mode auto",
    "Call MCP tool?": "--mcp-mode auto",
    "Load skill?": "--skills-mode auto",
    "Spawn a side agent?": "--subagents-mode auto",
}


class JsonEvents:
    """Writes one event per line and flushes, so a reader sees each step as it happens."""

    def __init__(self, out: TextIO):
        self.out = out

    def __call__(self, type_: str, **data: Any) -> None:
        self.out.write(json.dumps({"type": type_, **data}, ensure_ascii=False, default=str) + "\n")
        self.out.flush()


def _protect_stdout() -> TextIO:
    """Keeps the real stdout for events and points file descriptor 1 (and sys.stdout) at
    stderr, like `quark serve` does, so a stray print() can't break the JSON stream."""
    sys.stdout.flush()
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return out


def _route_approvals(agent: Agent, emit: JsonEvents) -> None:
    from .tools.approval import approve_all

    def reject(question: str, detail: str) -> bool:
        hint = AUTO_FLAGS.get(question) or ("--shell-allow-path" if question.startswith("Let this command write to") else "")
        emit("approval", question=question, detail=detail, approved=False, hint=hint)
        return False

    def route(tool) -> None:
        question = getattr(tool, "approval_question", None)
        if question and getattr(tool, "confirm", approve_all) is not approve_all:
            tool.confirm = functools.partial(reject, question)
        if hasattr(tool, "path_approver"):
            tool.path_approver = reject  # nobody to ask; --shell-allow-path opens one beforehand

    registry = agent.tools
    for tool in registry.all():
        route(tool)
    if getattr(agent, "hooks", None) is not None:
        # A PreToolUse hook that answers "ask" must not wait on stdin: nobody types there.
        from .hooks import HOOK_QUESTION

        agent.hooks.approver = functools.partial(reject, HOOK_QUESTION)
    original_register = registry.register

    def register(tool):
        route(tool)
        original_register(tool)

    registry.register = register


def _usage_since(before: dict, after: dict) -> dict[str, dict]:
    """What each model used during this turn, from the session's running totals."""
    fields = ("input", "output", "requests")
    turn: dict[str, dict] = {}
    for key, entry in after.items():
        old = before.get(key, {})
        delta = {field: entry.get(field, 0) - old.get(field, 0) for field in fields}
        if any(delta.values()):
            turn[key] = delta
    return turn


def run_json_turn(
    agent: Agent,
    text: str,
    *,
    provider_name: str,
    stream: bool = True,
    mode: str | None = None,
    out: TextIO | None = None,
) -> int:
    """Runs one turn and reports it as JSON lines. Returns the process exit code: 0 when the
    turn finished, 1 when it failed (an `error` event says why)."""
    if out is None:
        out = _protect_stdout()
    emit = JsonEvents(out)
    _route_approvals(agent, emit)
    agent.on_notice = lambda notice: emit("notice", text=notice)

    turn_mode = mode or agent.mode
    emit(
        "start",
        session=agent.session.name,
        provider=provider_name,
        model=agent.provider.model,
        mode=turn_mode,
        version=__version__,
    )

    calls = {"count": 0, "current": ""}

    def on_tool(name: str, arguments: dict, output: str | None) -> None:
        from .server import describe_call

        if output is None:
            calls["count"] += 1
            calls["current"] = str(calls["count"])
            emit("tool_start", id=calls["current"], name=name, arguments=arguments, label=describe_call(name, arguments))
        else:
            emit("tool_end", id=calls["current"], name=name, output=output, error=output.startswith("Error"))

    on_delta: Callable[[str], None] | None = (lambda chunk: emit("delta", text=chunk)) if stream else None
    on_reasoning: Callable[[str], None] | None = (lambda chunk: emit("reasoning", text=chunk)) if stream else None

    before = json.loads(json.dumps(agent.session.usage))
    started = time.monotonic()
    try:
        reply = agent.step(text, on_delta=on_delta, on_tool=on_tool, on_reasoning=on_reasoning, mode=mode)
    except KeyboardInterrupt:
        emit("error", message="interrupted")
        return 130
    except Exception as exc:  # noqa: BLE001 - the caller gets an event, not a traceback
        emit("error", message=_describe_error(exc))
        return 1
    for notice in agent.pop_notices():
        emit("notice", text=notice)
    from .pricing import session_usage_cost

    per_model = _usage_since(before, agent.session.usage)
    usage = {field: sum(entry[field] for entry in per_model.values()) for field in ("input", "output", "requests")}
    cost = session_usage_cost(per_model) if per_model else None
    emit(
        "result",
        text=reply,
        error=False,
        session=agent.session.name,
        usage=usage,
        models=per_model,
        cost=None if cost is None else round(cost, 6),
        tool_calls=calls["count"],
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return 0


def _describe_error(exc: Exception) -> str:
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        return f"{exc.response.status_code} from provider API: {exc.response.text[:500]}"
    if isinstance(exc, httpx.HTTPError):
        return f"network request to provider API failed: {exc}"
    return str(exc) or type(exc).__name__


def read_message(words: list[str], stdin: TextIO | None = None) -> str:
    """The message from the command line, plus whatever is piped in on stdin
    (`git diff | quark chat --json "review this"` sends both, the words first).

    With words on the command line, stdin is only read when it is a pipe or a file: some
    callers (CI runners, agent harnesses, ssh) leave an open socket or terminal on stdin that
    never ends, and reading it would hang forever. With no words, stdin is the message."""
    stdin = sys.stdin if stdin is None else stdin
    text = " ".join(words).strip()
    if stdin.isatty() or (text and not _is_pipe_or_file(stdin)):
        return text
    piped = stdin.read()
    if piped.strip():
        text = f"{text}\n\n{piped}" if text else piped
    return text.strip()


def _is_pipe_or_file(stream: TextIO) -> bool:
    import stat

    try:
        mode = os.fstat(stream.fileno()).st_mode
    except (AttributeError, OSError, ValueError):
        return True  # not a real file descriptor (a test's StringIO): read it
    return stat.S_ISFIFO(mode) or stat.S_ISREG(mode)


def run_json_chat(args, build_agent: Callable[[Any], Agent], provider_name: str) -> int:
    """`quark chat --json`: builds the agent and runs one turn. A failure to start (no API
    key, a bad flag) is reported as an `error` event too, so the caller only parses JSON."""
    out = _protect_stdout()
    emit = JsonEvents(out)
    text = read_message(args.message)
    if not text:
        emit("error", message="--json needs a message: quark chat --json \"...\" (or pipe it on stdin)")
        return 2
    try:
        agent = build_agent(args)
    except Exception as exc:  # noqa: BLE001
        emit("error", message=_describe_error(exc))
        return 1
    return run_json_turn(
        agent,
        text,
        provider_name=provider_name,
        stream=not args.no_stream,
        mode="plan" if getattr(args, "plan", False) else None,
        out=out,
    )
