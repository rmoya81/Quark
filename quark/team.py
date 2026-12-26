"""/equipo: a small development team of named subagents, each with its own instructions,
tools and model, run one after another on one task:

    arquitecto (plan) -> senior (code) -> junior (tests) -> reviewer (verdict)

The seven roles (also devops, pm and researcher, for spawn_agent) ship as templates in
quark/team_roles/. `/equipo init` copies them to .agents/agents/ in the workspace, where
they can be edited like any other named subagent (see user_agents.py); a role defined
there, in .claude/agents/ or in ~/.quark/agents/ replaces the bundled one. A role can run
on another model (`model:`) or on another provider profile from ~/.quark/config.json
(`profile:`).

Each role works in its own isolated copy of the workspace (as spawn_agent does) and its
changes are merged back before the next one starts, so the junior tests the senior's code
and the reviewer reads both. Roles that list Bash get the main agent's shell, with the
same approval, sandbox and network settings.

After the reviewer, Quark checks the result itself: the changed Python files must compile
and the project's tests must pass (the command is guessed from the project, or set with
`team_test_command` in ~/.quark/config.json or QUARK_TEAM_TEST_COMMAND; "off" skips it).
If the reviewer asked for changes or the check failed, the senior gets one round to fix
it, the check runs again and, when the reviewer had asked for changes, the reviewer looks
again. The closing line says how it ended."""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from . import config
from .message import Message, from_a_person
from .tools.approval import approve_all
from .tools.cancel import is_cancelled
from .user_agents import AgentDefinition, agent_roots, discover_agents, load_agent

if TYPE_CHECKING:
    from .agent import Agent

TEAM_COMMANDS = ("/equipo", "/team")
TEAM_SUBCOMMANDS = ("init", "roles")
ROLES = ("arquitecto", "senior", "junior", "reviewer", "devops", "pm", "researcher")
CHAIN = ("arquitecto", "senior", "junior", "reviewer")
TEMPLATES_DIR = Path(__file__).parent / "team_roles"
# The models each role used in the Hermes setup these roles come from (Ollama cloud models).
# `/equipo init` writes them into the files when Quark runs on Ollama; elsewhere "inherit".
OLLAMA_MODELS = {
    "arquitecto": "nemotron-3-super:cloud",
    "senior": "nemotron-3-super:cloud",
    "junior": "nemotron-3-super:cloud",
    "reviewer": "deepseek-v4-pro:cloud",
    "devops": "qwen3.5:cloud",
    "pm": "nemotron-3-super:cloud",
    "researcher": "nemotron-3-super:cloud",
}
# How much of each role's answer is passed on to the next roles, and kept in the conversation.
MAX_HANDOFF_CHARS = 8000
MAX_KEPT_CHARS = 6000
# The file lists in spawn_agent's closing note (see tools/subagent._summary).
CHANGED = re.compile(r"Changed: ([^\]\n]+)\]|(?:Merged cleanly|Merged into the workspace): ([^\n]+?)\. Left with")
VERDICT = re.compile(r"verdict\s*:\s*(approve[d]?|changes needed)", re.IGNORECASE)
# The check after the reviewer: how long the tests may take, and how much of their output
# goes to the senior and into the conversation.
TEST_TIMEOUT = 600
MAX_TEST_OUTPUT_CHARS = 4000
FIX_ROUNDS = 1
EXIT_CODE = re.compile(r"\[exit code (-?\d+)\]\s*$")
# Output that means the runner itself is missing, not that a test failed.
NO_RUNNER = re.compile(r"No module named pytest|command not found|is not recognized as|Missing script: \"?test", re.IGNORECASE)

USAGE = (
    "Usage: /equipo TASK runs the team on TASK (arquitecto -> senior -> junior -> reviewer); "
    "/equipo lists the roles; /equipo init copies them to .agents/agents/ to edit them."
)


def team_task(text: str) -> str | None:
    """The task of an `/equipo TASK` (or `/team TASK`) message; None for anything else,
    including `/equipo`, `/equipo init` and `/equipo roles`, which are instant commands."""
    head, _, rest = text.strip().partition(" ")
    rest = rest.strip()
    if head.lower() not in TEAM_COMMANDS or not rest:
        return None
    if rest.lower() in TEAM_SUBCOMMANDS:
        return None
    return rest


def bundled_roles() -> dict[str, AgentDefinition]:
    roles = {}
    for name in ROLES:
        definition = load_agent(TEMPLATES_DIR / f"{name}.md", name)
        if definition is not None:
            roles[name] = definition
    return roles


def resolve_roles(workspace: Path, user_dir: Path | None = None, home: Path | None = None) -> dict[str, AgentDefinition]:
    """Every role, from the user's own subagent files when one has the role's name, else
    the bundled template."""
    roles = bundled_roles()
    for definition in discover_agents(agent_roots(workspace, user_dir or config.CONFIG_DIR, home)):
        if definition.name.lower() in roles:
            roles[definition.name.lower()] = definition
    return roles


def render_template(name: str, provider_name: str) -> str:
    text = (TEMPLATES_DIR / f"{name}.md").read_text(encoding="utf-8")
    if provider_name == "ollama" and name in OLLAMA_MODELS:
        text = text.replace("\nmodel: inherit\n", f"\nmodel: {OLLAMA_MODELS[name]}\n", 1)
    return text


def init_roles(workspace: Path, provider_name: str) -> str:
    """Copies the seven templates to <workspace>/.agents/agents/, leaving existing files alone."""
    target = workspace / ".agents" / "agents"
    target.mkdir(parents=True, exist_ok=True)
    written, kept = [], []
    for name in ROLES:
        path = target / f"{name}.md"
        if path.exists():
            kept.append(name)
            continue
        path.write_text(render_template(name, provider_name), encoding="utf-8")
        written.append(name)
    lines = []
    if written:
        lines.append(f"Wrote {len(written)} role(s) to {target}: {', '.join(written)}.")
    if kept:
        lines.append(f"Already there, left as they are: {', '.join(kept)}.")
    lines.append(
        "Edit a file to change that role's instructions, tools (tools:), model (model:) or "
        "provider profile (profile:)."
    )
    if provider_name == "ollama":
        lines.append("Each role uses the Ollama cloud model it had in Joshua; change model: to use another one.")
    else:
        lines.append("Every role uses the current model (model: inherit) until you set one.")
    return "\n".join(lines)


def _workspace(agent: "Agent") -> Path:
    read_file = agent.tools.get("read_file")
    return Path(getattr(read_file, "workspace", None) or Path.cwd())


def _has_shell(agent: "Agent") -> bool:
    """Whether this run has a shell, including one still locked behind request_tools."""
    index = agent.tools.get("request_tools")
    return agent.tools.get("run_shell") is not None or (index is not None and index.offers("shell"))


def _shell(agent: "Agent"):
    """The main agent's run_shell, or None when the shell is off. With progressive tools it may
    not be loaded yet: unlocking it as the model would registers it, so the front end routes its
    approvals like any other tool's."""
    index = agent.tools.get("request_tools")
    if agent.tools.get("run_shell") is None and index is not None:
        index.unlock("shell")
    return agent.tools.get("run_shell")


def _profiles(agent: "Agent"):
    try:
        from .commands import _profiles as load

        return load(agent)
    except Exception:  # noqa: BLE001 - a broken profile config shouldn't stop the team
        return getattr(agent, "profiles", None)


def describe_model(definition: AgentDefinition, provider, profiles=None) -> str:
    """Where a role runs, for the roster and progress lines."""
    model = definition.resolve_model(getattr(provider, "name", ""))
    if definition.profile:
        where = f"profile {definition.profile}"
        if profiles is not None and definition.profile in getattr(profiles, "specs", {}):
            where += f" ({profiles.describe(definition.profile)})"
        elif profiles is not None and definition.profile != "main":
            where += " (not found: current model)"
        return f"{where}, model {model}" if model else where
    return model or f"{provider.model} (current)"


def roster(agent: "Agent") -> str:
    workspace = _workspace(agent)
    roles = resolve_roles(workspace)
    profiles = _profiles(agent)
    shell = _has_shell(agent)
    lines = ["The team (/equipo TASK runs arquitecto -> senior -> junior -> reviewer):\n"]
    for name in ROLES:
        definition = roles.get(name)
        if definition is None:
            continue
        tools, _ = definition.allowed_tools(
            ["read_file", "write_file", "edit_file", "delete_file", "list_dir", "search_files", "web_search", "web_fetch", "run_shell"]
        )
        if "run_shell" in tools and not shell:
            tools.remove("run_shell")
        origin = "bundled template" if definition.path and definition.path.parent == TEMPLATES_DIR else str(definition.path)
        lines.append(
            f"- {name}: {describe_model(definition, agent.provider, profiles)}; tools: {', '.join(tools)}; {origin}"
        )
    if not shell:
        lines.append("\nThe shell is off in this run, so no role can run commands (tests included).")
    if not (workspace / ".agents" / "agents" / "senior.md").exists():
        lines.append("\n/equipo init copies the roles to .agents/agents/ so you can change their models and tools.")
    return "\n".join(lines)


def team_command(agent: "Agent", argument: str) -> str | None:
    """/equipo and /equipo init|roles (instant); None for /equipo TASK, which is a turn."""
    words = argument.split()
    if not words or words == ["roles"]:
        return roster(agent)
    if words == ["init"]:
        try:
            # Ollama runs through the OpenAI-compatible provider, which marks it is_ollama.
            name = "ollama" if getattr(agent.provider, "is_ollama", False) else getattr(agent.provider, "name", "")
            return init_roles(_workspace(agent), name)
        except OSError as exc:
            return f"Error: {exc}"
    return None


def _python() -> str:
    return "python" if shutil.which("python") else "python3"


def test_command(workspace: Path) -> str | None:
    """The command that runs the project's tests: QUARK_TEAM_TEST_COMMAND or
    `team_test_command` in the config if set ("off" for none), else a guess from the
    project's files. None when there's nothing to run."""
    configured = os.environ.get("QUARK_TEAM_TEST_COMMAND") or config.load_saved_config().get("team_test_command")
    if configured:
        return None if str(configured).strip().lower() == "off" else str(configured)
    package = workspace / "package.json"
    if package.is_file():
        try:
            script = (json.loads(package.read_text(encoding="utf-8")).get("scripts") or {}).get("test", "")
        except (OSError, ValueError, AttributeError):
            script = ""
        if script and "no test specified" not in script:
            return "npm test"
    if (workspace / "Cargo.toml").is_file():
        return "cargo test"
    if (workspace / "go.mod").is_file():
        return "go test ./..."
    python_markers = ("pytest.ini", "conftest.py", "tox.ini")
    has_tests = any((workspace / name).is_file() for name in python_markers) or any(
        next(folder.glob(pattern), None) is not None
        for folder in (workspace, workspace / "tests", workspace / "test")
        if folder.is_dir()
        for pattern in ("test_*.py", "*_test.py")
    )
    if has_tests:
        # -B and no cache: the run leaves no __pycache__ or .pytest_cache in the workspace.
        return f"{_python()} -B -m pytest -q -p no:cacheprovider"
    return None


def syntax_errors(workspace: Path, changed: list[str]) -> list[str]:
    """Changed Python files that don't compile (e.g. an IndentationError), checked here so
    it needs neither the shell nor a test suite."""
    errors = []
    for name in changed:
        path = workspace / name
        if path.suffix != ".py" or not path.is_file():
            continue
        try:
            compile(path.read_text(encoding="utf-8", errors="replace"), name, "exec")
        except SyntaxError as exc:
            errors.append(f"{name}:{exc.lineno}: {type(exc).__name__}: {exc.msg}")
    return errors


def _changed_files(reports: dict[str, str]) -> list[str]:
    changed: list[str] = []
    for report in reports.values():
        for groups in CHANGED.findall(report):
            for name in ",".join(groups).split(","):
                name = name.strip()
                if name and name != "(none)" and name not in changed:
                    changed.append(name)
    return changed


class Check:
    """How the check after the reviewer went: `ok` is True (passed), False (failed) or
    None (nothing could be run); `detail` is the output to show and pass on."""

    def __init__(self, ok: bool | None, line: str, detail: str = ""):
        self.ok, self.line, self.detail = ok, line, detail


def run_check(agent: "Agent", workspace: Path, changed: list[str], on_tool=None) -> Check:
    errors = syntax_errors(workspace, changed)
    if errors:
        return Check(False, f"Check: {len(errors)} changed file(s) don't compile.", "\n".join(errors))
    command = test_command(workspace)
    if command is None:
        return Check(None, "Check: no test command found (set team_test_command), so no tests were run.")
    shell = agent.tools.get("run_shell")
    if shell is None:
        return Check(None, f"Check: the shell is off, so the tests ({command}) were not run.")
    arguments = {"command": command, "timeout": TEST_TIMEOUT}
    if on_tool:
        on_tool("run_shell", arguments, None)
    try:
        output = shell.run(command=command, timeout=TEST_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - report it instead of stopping the turn
        output = f"Error: {exc}"
    if on_tool:
        on_tool("run_shell", arguments, _cut(output, 2000))
    detail = _cut(output, MAX_TEST_OUTPUT_CHARS)
    if output.startswith("Error: command rejected"):
        return Check(None, f"Check: running the tests ({command}) was not approved.")
    if output.startswith("Error"):
        return Check(False, f"Check: the tests ({command}) didn't finish.", detail)
    match = EXIT_CODE.search(output)
    code = int(match.group(1)) if match else 1
    if code == 0:
        return Check(True, f"Check: tests pass ({command}).", detail)
    if code == 5 and "pytest" in command:
        return Check(None, f"Check: {command} found no tests.", detail)
    if NO_RUNNER.search(output):
        return Check(None, f"Check: the test runner isn't available ({command}); set team_test_command.", detail)
    return Check(False, f"Check: tests fail ({command}, exit code {code}).", detail)


def _verdict(report: str) -> str | None:
    """"approve", "changes" or None (no verdict line)."""
    found = VERDICT.findall(report)
    if not found:
        return None
    return "approve" if found[-1].lower().startswith("approve") else "changes"


def _cut(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half].rstrip()}\n... (cut) ...\n{text[-half:].lstrip()}"


def _brief(role: str, task: str, reports: dict[str, str], fixing: str = "") -> str:
    parts = [f"Task from the user:\n{task}"]
    titles = {
        "arquitecto": "The architect's plan",
        "senior": "What the senior developer did (their report and diff)",
        "junior": "What the junior developer tested (their report and diff)",
        "reviewer": "The reviewer's review",
        "senior (fixes)": "What the senior developer fixed (their report and diff)",
    }
    for previous, report in reports.items():
        parts.append(f"{titles.get(previous, previous)}:\n{_cut(report, MAX_HANDOFF_CHARS)}")
    instruction = {
        "arquitecto": "Write the plan for this task.",
        "senior": "Implement the task following the architect's plan.",
        "junior": "Write and run tests for the senior's change. Report failures; don't fix the code.",
        "reviewer": "Review the change (read the changed files) and end with your verdict line.",
    }[role]
    if fixing and role == "senior":
        parts.append(f"Problems to fix now:\n{fixing}")
        instruction = (
            "Fix the problems above in the code that is already in the workspace (the change is "
            "there). Change only what is needed to fix them, and say what you changed."
        )
    elif fixing and role == "reviewer":
        instruction = (
            "This is the second look after the senior's fixes: check that what you asked for is "
            "fixed (read the changed files) and end with your verdict line."
        )
    parts.append(instruction)
    return "\n\n".join(parts)


def run_team(
    agent: "Agent",
    text: str,
    task: str,
    on_delta: Callable[[str], None] | None = None,
    on_tool: Callable[[str, dict, "str | None"], None] | None = None,
    cancel: threading.Event | None = None,
) -> str:
    """Runs one /equipo turn: records it in the session like any turn, with a file checkpoint
    so /undo takes the whole team's changes back."""
    from .tools.subagent import SpawnAgentTool

    # What was streamed since the last role's heading: the turn's reply (see the end).
    tail: list[str] = []

    def say(chunk: str) -> None:
        tail.append(chunk)
        if on_delta:
            on_delta(chunk)

    agent.session.append(Message(role="user", content=from_a_person(text)))
    if (agent.running_mode or agent.mode) == "plan":
        return agent._finish("/equipo changes files, so it doesn't run in Plan mode. Switch to Build mode (/build) first.")

    workspace = _workspace(agent)
    roles = resolve_roles(workspace)
    missing = [name for name in CHAIN if name not in roles]
    if missing:
        return agent._finish(f"Error: no definition for role(s) {', '.join(missing)}.")
    provider = agent.provider
    profiles = _profiles(agent)
    tool = SpawnAgentTool(workspace, provider, confirm=approve_all, agents=[roles[name] for name in CHAIN])
    tool.profiles = profiles
    tool.shell_template = _shell(agent)

    if agent.checkpoints is not None and agent.checkpoints.enabled:
        try:
            agent.session.messages[-1].checkpoint = agent.checkpoints.snapshot()
            agent._turn_checkpointed = True
        except Exception as exc:  # noqa: BLE001 - never stop a turn for this
            agent.notices.append(f"File checkpoints are off for this workspace ({exc}); /undo won't restore files.")
    agent.session.save()

    reports: dict[str, str] = {}
    failed: list[str] = []
    stopped = None
    steps = len(CHAIN)

    def cancelled() -> bool:
        return (cancel is not None and cancel.is_set()) or is_cancelled()

    def run_role(role: str, key: str, number: int, fixing: str = "") -> str:
        definition = roles[role]
        label = role if key == role else key
        say(f"{'' if number == 1 else chr(10) * 2}### {number}/{steps} · {label} · {describe_model(definition, provider, profiles)}\n\n")
        tail.clear()
        brief = _brief(role, task, reports, fixing)
        arguments = {"agent": role, "task": brief[:200]}
        if on_tool:
            on_tool("spawn_agent", arguments, None)
        try:
            output = tool.run(task=brief, agent=role)
        except Exception as exc:  # noqa: BLE001 - report it as the role's answer
            output = f"Error: {exc}"
        if on_tool:
            on_tool("spawn_agent", arguments, _cut(output, 2000))
        if output.lstrip().startswith("Error:"):
            where = definition.path if definition.path and definition.path.parent != TEMPLATES_DIR else "/equipo init"
            output += f"\n\n(If the model or profile is wrong, change model:/profile: in {where}.)"
            failed.append(key)
        reports[key] = output
        say(output.strip())
        return output

    for number, role in enumerate(CHAIN, start=1):
        if cancelled():
            stopped = "Stopped by the user."
            break
        run_role(role, role, number)
        if role in failed and role in ("arquitecto", "senior"):
            stopped = f"Stopped: the {role} failed, so the next roles have nothing to work on."
            break

    verdict = _verdict(reports.get("reviewer", ""))
    check = None
    fixed = None  # None: no fix round; else the round's outcome
    if not stopped and not cancelled():
        say("\n")  # front ends start a line before a tool call; the reply must match what they show
        check = run_check(agent, workspace, _changed_files(reports), on_tool)
        say(f"\n\n{check.line}" + (f"\n```\n{check.detail.strip()}\n```" if check.ok is False and check.detail else ""))
        for _ in range(FIX_ROUNDS):
            problems = []
            if verdict == "changes":
                problems.append(f"The reviewer asked for changes:\n{_cut(reports['reviewer'], MAX_HANDOFF_CHARS)}")
            if check.ok is False:
                problems.append(f"{check.line}\n{check.detail}")
            if not problems or cancelled():
                break
            steps += 2 if verdict == "changes" else 1
            run_role("senior", "senior (fixes)", len(CHAIN) + 1, "\n\n".join(problems))
            if "senior (fixes)" in failed:
                fixed = False
                break
            say("\n")
            check = run_check(agent, workspace, _changed_files(reports), on_tool)
            say(f"\n\n{check.line}" + (f"\n```\n{check.detail.strip()}\n```" if check.ok is False and check.detail else ""))
            if verdict == "changes" and not cancelled():
                run_role("reviewer", "reviewer (2nd look)", len(CHAIN) + 2, "fixes")
                if "reviewer (2nd look)" not in failed:
                    verdict = _verdict(reports["reviewer (2nd look)"])
            fixed = check.ok is not False and verdict != "changes"
        if cancelled():
            stopped = "Stopped by the user."

    summary = []
    if stopped:
        summary.append(stopped)
    elif verdict:
        approved = verdict == "approve"
        if approved:
            summary.append("Reviewer: approved.")
        elif fixed is None:
            summary.append(
                "Reviewer: changes needed (see the review above). Ask for the fixes, or run /equipo again with them."
            )
        else:
            summary.append("Reviewer: still asks for changes after one round of fixes (see the review above).")
    elif "reviewer" in reports and "reviewer" not in failed:
        summary.append(
            "Reviewer: no verdict (no 'Verdict: approve' or 'Verdict: changes needed' line), so "
            "treat the change as unreviewed: check it, or run the tests, before keeping it."
        )
    if "junior" in failed:
        summary.append("The junior failed, so the change has no new tests.")
    if "reviewer" in failed:
        summary.append("The reviewer failed, so the change wasn't reviewed.")
    if fixed is not None:
        summary.append("After one round of fixes:" if fixed else "One round of fixes didn't solve everything:")
    if "senior (fixes)" in failed:
        summary.append("The senior failed while fixing.")
    if check is not None:
        summary.append(check.line)
        if check.ok is False:
            summary.append("The change is in the workspace but broken: fix it, or /undo.")
    changed = _changed_files(reports)
    if changed:
        summary.append(f"Files changed: {', '.join(changed)}.")
    summary.append("/undo takes back every file the team changed.")
    closing = "\n\n---\n" + " ".join(summary)
    say(closing)

    kept = [f"/equipo: {task}"]
    for role, report in reports.items():
        kept.append(f"## {role}\n{_cut(report, MAX_KEPT_CHARS)}")
    kept.append(" ".join(summary))
    agent.session.append(Message(role="assistant", content="\n\n".join(kept)))
    agent.session.save()
    # What the front ends show as the reply is what was streamed since the last role started
    # (its answer, the check and the closing line), so a UI that puts the reply in place of
    # the last streamed text doesn't show it twice. The session keeps every role's report.
    return "".join(tail).strip()
