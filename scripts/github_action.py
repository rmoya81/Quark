"""Runs one `quark chat --json` turn for the GitHub Action in action.yml.

Everything comes in through environment variables (the prompt included, so nothing a user
wrote is ever pasted into a shell). The JSON events go to a file, the job log gets one
readable line per step, and the reply, cost and exit code become the step's outputs and
its summary. It runs on the runner's Python, where the action has just installed Quark.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import uuid
from pathlib import Path


def build_command(env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """The `quark` command line and the environment to run it in."""
    from quark.config import API_KEY_ENV_VARS

    provider = env.get("QUARK_ACTION_PROVIDER", "").strip() or "anthropic"
    command = [sys.executable, "-m", "quark", "--provider", provider]
    if env.get("QUARK_ACTION_MODEL", "").strip():
        command += ["--model", env["QUARK_ACTION_MODEL"].strip()]
    if env.get("QUARK_ACTION_BASE_URL", "").strip():
        command += ["--base-url", env["QUARK_ACTION_BASE_URL"].strip()]
    command += ["--shell-mode", env.get("QUARK_ACTION_SHELL", "").strip() or "off"]
    mode = env.get("QUARK_ACTION_MODE", "").strip().lower() or "plan"
    if mode not in ("plan", "build"):
        raise ValueError(f"mode must be plan or build, not {mode!r}")
    if mode == "build":
        command += ["--edit-mode", "auto"]
    command += shlex.split(env.get("QUARK_ACTION_EXTRA", ""))
    command += ["--session", f"github-{env.get('GITHUB_RUN_ID') or uuid.uuid4().hex[:8]}"]
    command += ["chat", "--json"]
    if mode == "plan":
        command.append("--plan")

    child = dict(env)
    key = env.get("QUARK_ACTION_KEY", "")
    key_var = API_KEY_ENV_VARS.get(provider)
    if key and key_var:
        child[key_var] = key  # an environment variable, not a command-line argument
    child.pop("QUARK_ACTION_KEY", None)
    return command, child


def describe(event: dict) -> str | None:
    """One readable line for the job log, or None for events too small to show."""
    kind = event.get("type")
    if kind == "start":
        return f"Quark {event.get('version')} · {event.get('provider')}/{event.get('model')} · {event.get('mode')} mode"
    if kind == "tool_start":
        return f"  · {event.get('label') or event.get('name')}"
    if kind == "tool_end" and event.get("error"):
        first = (event.get("output") or "").strip().splitlines()[:1]
        return f"    ✗ {first[0][:160] if first else 'error'}"
    if kind == "approval":
        return f"  ! rejected: {event.get('question')} {event.get('detail')} (allow it with {event.get('hint')})"
    if kind == "notice":
        return f"Note: {event.get('text')}"
    if kind == "error":
        return f"::error title=Quark::{event.get('message')}"
    return None


def write_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    delimiter = f"QUARK_{uuid.uuid4().hex}"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")


def write_summary(result: dict | None, error: str | None) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("### Quark\n\n")
        if error:
            handle.write(f"Failed: {error}\n")
            return
        if result is None:
            handle.write("No result.\n")
            return
        handle.write(f"{result.get('text', '').strip()}\n\n")
        usage = result.get("usage") or {}
        cost = result.get("cost")
        cost_text = f", ~${cost:.4f}" if isinstance(cost, (int, float)) else ""
        handle.write(
            f"<sub>{result.get('tool_calls', 0)} tool call(s), {usage.get('input', 0):,} input and "
            f"{usage.get('output', 0):,} output tokens{cost_text}, {result.get('duration_ms', 0) / 1000:.1f} s</sub>\n"
        )


def main() -> int:
    prompt = os.environ.get("QUARK_PROMPT", "")
    events_path = Path(os.environ.get("RUNNER_TEMP") or ".") / "quark-events.jsonl"
    write_output("events", str(events_path))
    try:
        command, env = build_command(dict(os.environ))
    except ValueError as exc:
        print(f"::error title=Quark::{exc}", file=sys.stderr)
        write_output("exit-code", "2")
        return 2

    result: dict | None = None
    error: str | None = None
    with events_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", env=env)
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(prompt)
        process.stdin.close()
        for line in process.stdout:
            log.write(line)
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                print(line.rstrip(), file=sys.stderr)
                continue
            if event.get("type") == "result":
                result = event
            elif event.get("type") == "error":
                error = event.get("message")
            text = describe(event)
            if text:
                print(text, flush=True)
        code = process.wait()

    if result is not None:
        print("\n" + result.get("text", "").strip())
    write_output("result", (result or {}).get("text", ""))
    cost = (result or {}).get("cost")
    write_output("cost", "" if cost is None else str(cost))
    write_output("exit-code", str(code))
    write_summary(result, error)
    return code


if __name__ == "__main__":
    sys.exit(main())
