"""Flows: your own chains of agents, each step with its own name, model and job, set up in
Settings › Models (quark web, desktop app) and kept in ~/.quark/config.json:

    "flows": {
        "Planificar y revisar": {
            "steps": [
                {"name": "Planificador", "profile": "main", "model": "glm-5.3:cloud",
                 "does": "Write a short plan...", "edits": false},
                {"name": "Programador", "profile": "strata", "does": "Do the task...", "edits": true},
                {"name": "Revisor", "profile": "main", "does": "Review...", "edits": false}
            ]
        }
    },
    "active_flow": "Planificar y revisar"

With a flow active (the way of working chosen in Settings), every message of the person runs
through its steps, one after another, like /equipo does with its fixed roles (see team.py):
each step is a side agent in its own copy of the project, gets the task and what the earlier
steps said, and its changes are merged back before the next one starts. The last step's answer
is the reply. A message that starts with "/" is never sent through the flow.

`profile` is a provider profile ("main" = the one Quark starts with); `model`, when set, picks
another model of that profile's provider (as a subagent's `model:` does). `edits` false gives
the step only the tools that read."""

from __future__ import annotations

import re
import threading
from typing import TYPE_CHECKING, Callable

from . import config
from .i18n import tr
from .message import Message, from_a_person
from .tools.approval import approve_all
from .tools.cancel import is_cancelled
from .user_agents import AgentDefinition

if TYPE_CHECKING:
    from .agent import Agent

MAX_STEPS = 8
NAME_RE = re.compile(r"^[^\x00-\x1f/\\]{1,40}$")
# What a step that doesn't change files may use.
READ_TOOLS = ["read_file", "list_dir", "search_files", "web_search", "web_fetch"]
MAX_HANDOFF_CHARS = 8000
MAX_KEPT_CHARS = 6000


class FlowError(ValueError):
    pass


def load_flows(saved: dict | None = None) -> dict[str, dict]:
    saved = config.load_saved_config() if saved is None else saved
    flows = saved.get("flows") or {}
    if not isinstance(flows, dict):
        return {}
    return {str(name): flow for name, flow in flows.items() if isinstance(flow, dict) and isinstance(flow.get("steps"), list)}


def active_flow(saved: dict | None = None) -> tuple[str, dict] | None:
    """The flow every message goes through now, or None (one model, or worker + expert)."""
    saved = config.load_saved_config() if saved is None else saved
    name = saved.get("active_flow")
    if not name:
        return None
    flow = load_flows(saved).get(name)
    return (name, flow) if flow and flow["steps"] else None


def clean_steps(steps: list, known_profiles: set[str]) -> list[dict]:
    if not isinstance(steps, list) or not steps:
        raise FlowError("A flow needs at least one step.")
    if len(steps) > MAX_STEPS:
        raise FlowError(f"A flow has at most {MAX_STEPS} steps.")
    clean = []
    for number, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            raise FlowError(f"Step {number} is not valid.")
        name = str(step.get("name") or "").strip() or f"Step {number}"
        profile = str(step.get("profile") or "main").strip()
        if profile not in known_profiles:
            raise FlowError(f"Step {number} ({name}): no provider profile named '{profile}'.")
        entry = {"name": name[:40], "profile": profile, "does": str(step.get("does") or "").strip()[:4000],
                 "edits": step.get("edits", True) is not False}
        model = str(step.get("model") or "").strip()
        if model:
            entry["model"] = model
        clean.append(entry)
    return clean


def save_flow(name: str, steps: list, previous: str | None = None) -> dict:
    """Adds or replaces a flow; renaming keeps it active if it was."""
    from .routing import MAIN_PROFILE, load_profiles

    name = (name or "").strip()
    if not NAME_RE.match(name):
        raise FlowError("A flow's name is 1 to 40 characters, without / or \\.")
    saved = config.load_saved_config()
    flows = dict(load_flows(saved))
    if name != previous and name in flows:
        raise FlowError(f"There is already a flow called '{name}'.")
    clean = clean_steps(steps, set(load_profiles(saved)) | {MAIN_PROFILE})
    # A step given a model of main's provider keeps it, and its provider, when main changes later.
    if any(step["profile"] == MAIN_PROFILE and step.get("model") for step in clean):
        from .profile_setup import profile_for

        for step in clean:
            if step["profile"] == MAIN_PROFILE and step.get("model"):
                step["profile"] = profile_for(MAIN_PROFILE, step["model"], saved, main_ok=False)
                saved = config.load_saved_config()
                flows = dict(load_flows(saved))
    if previous and previous != name:
        flows.pop(previous, None)
        if saved.get("active_flow") == previous:
            saved["active_flow"] = name
    flows[name] = {"steps": clean}
    saved["flows"] = flows
    config.save_config(saved)
    return flows[name]


def remove_flow(name: str) -> None:
    saved = config.load_saved_config()
    flows = dict(load_flows(saved))
    if name not in flows:
        raise FlowError(f"No flow called '{name}'.")
    del flows[name]
    saved["flows"] = flows
    if saved.get("active_flow") == name:
        saved.pop("active_flow", None)
    config.save_config(saved)


def set_active(name: str | None) -> None:
    saved = config.load_saved_config()
    if name:
        if name not in load_flows(saved):
            raise FlowError(f"No flow called '{name}'.")
        saved["active_flow"] = name
    else:
        saved.pop("active_flow", None)
    config.save_config(saved)


def profiles_in_use(saved: dict | None = None) -> dict[str, list[str]]:
    """profile name -> the flows whose steps run on it."""
    used: dict[str, list[str]] = {}
    for name, flow in load_flows(saved).items():
        for step in flow["steps"]:
            used.setdefault(step.get("profile") or "main", [])
            if name not in used[step.get("profile") or "main"]:
                used[step.get("profile") or "main"].append(name)
    return used


def _definition(step: dict, number: int) -> AgentDefinition:
    does = step.get("does") or "Do your part of the task."
    prompt = (
        f"You are \"{step['name']}\", step {number} of a chain of agents working on one task for "
        f"a person. Your job in the chain:\n{does}\n\nThe person reads only the last step's "
        "answer, so the last step answers them directly, in their language."
    )
    return AgentDefinition(
        name=f"step-{number}",
        description=step["name"],
        prompt=prompt,
        tools=None if step.get("edits", True) else list(READ_TOOLS),
        model=step.get("model") or None,
        profile=step.get("profile") or None,
    )


def _cut(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half].rstrip()}\n... (cut) ...\n{text[-half:].lstrip()}"


def _brief(task: str, reports: list[tuple[str, str]], last: bool) -> str:
    parts = [f"The person's message:\n{task}"]
    for name, report in reports:
        parts.append(f"What \"{name}\" (an earlier step) said:\n{_cut(report, MAX_HANDOFF_CHARS)}")
    parts.append(
        "Do your step now. You are the last step: your answer is what the person reads."
        if last
        else "Do your step now. Your answer goes to the next step, not to the person."
    )
    return "\n\n".join(parts)


def describe_step(step: dict, agent: "Agent") -> str:
    profiles = getattr(agent, "profiles", None)
    model = step.get("model")
    if not model:
        try:
            model = profiles.get(step.get("profile") or "main").model if profiles is not None else agent.provider.model
        except Exception:  # noqa: BLE001 - only a label
            model = step.get("profile") or "main"
    return model


def _shown(output: str) -> str:
    """A step's answer as the person sees it: Quark's own notes in it (an error, "[No files
    changed.]") in their language; what the model wrote stays as it is."""
    parts = output.strip().split("\n\n")
    return "\n\n".join(tr(p) if p.startswith(("[", "Error:")) else p for p in parts)


def run_flow(
    agent: "Agent",
    text: str,
    name: str,
    flow: dict,
    on_delta: Callable[[str], None] | None = None,
    on_tool: Callable[[str, dict, "str | None"], None] | None = None,
    cancel: threading.Event | None = None,
) -> str:
    """One turn through a flow: recorded in the session like any turn, with a file checkpoint
    so /undo takes back every step's changes."""
    from .team import _profiles, _shell, _workspace
    from .tools.subagent import SpawnAgentTool

    tail: list[str] = []

    def say(chunk: str) -> None:
        tail.append(chunk)
        if on_delta:
            on_delta(chunk)

    agent.session.append(Message(role="user", content=from_a_person(text)))
    steps = flow["steps"]
    if (agent.running_mode or agent.mode) == "plan" and any(s.get("edits", True) for s in steps):
        return agent._finish(
            tr(
                f"The flow \"{name}\" changes files, so it doesn't run in Plan mode. Switch to Build mode, "
                "or choose \"One model\" in Settings › Models."
            )
        )
    workspace = _workspace(agent)
    definitions = [_definition(step, n) for n, step in enumerate(steps, start=1)]
    tool = SpawnAgentTool(workspace, agent.provider, confirm=approve_all, agents=definitions)
    tool.profiles = _profiles(agent)
    tool.shell_template = _shell(agent)
    if agent.checkpoints is not None and agent.checkpoints.enabled:
        try:
            agent.session.messages[-1].checkpoint = agent.checkpoints.snapshot()
            agent._turn_checkpointed = True
        except Exception as exc:  # noqa: BLE001 - never stop a turn for this
            agent.notices.append(f"File checkpoints are off for this workspace ({exc}); /undo won't restore files.")
    agent.session.save()

    reports: list[tuple[str, str]] = []
    headings: list[str] = []
    stopped = None
    for number, (step, definition) in enumerate(zip(steps, definitions), start=1):
        if (cancel is not None and cancel.is_set()) or is_cancelled():
            stopped = tr("Stopped by the user.")
            break
        last = number == len(steps)
        heading = f"### {number}/{len(steps)} · {step['name']} · {describe_step(step, agent)}"
        headings.append(heading)
        say(f"{'' if number == 1 else chr(10) * 2}{heading}\n\n")
        tail.clear()
        brief = _brief(text, reports, last)
        arguments = {"agent": step["name"], "task": text[:200]}
        if on_tool:
            on_tool("spawn_agent", arguments, None)
        try:
            output = tool.run(task=brief, agent=definition.name)
        except Exception as exc:  # noqa: BLE001 - shown as the step's answer
            output = f"Error: {exc}"
        if on_tool:
            on_tool("spawn_agent", arguments, _cut(output, 2000))
        reports.append((step["name"], output))
        say(_shown(output))
        if output.lstrip().startswith("Error:"):
            stopped = tr(f"Stopped: \"{step['name']}\" failed, so the next steps have nothing to work on.")
            break
    if stopped:
        say(f"\n\n---\n{stopped}")
    # Kept as it was shown (the person's message is already in the session, just before).
    kept = [f"{heading}\n\n{_shown(_cut(report, MAX_KEPT_CHARS))}" for heading, (_, report) in zip(headings, reports)]
    if stopped:
        kept.append(stopped)
    agent.session.append(Message(role="assistant", content="\n\n".join(kept)))
    agent.session.save()
    return "".join(tail).strip()
