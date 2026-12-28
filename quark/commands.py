from __future__ import annotations

import re

from .memory import memory_command
from .tools.workspace import ReadRoots


def parse_fork_argument(session, argument: str) -> tuple[str, int | None]:
    """'/fork <name> [messages-back]' -> (new session name, how many of `session`'s
    messages to keep). No messages-back keeps all of them (branch from right now);
    N > 0 drops the last N messages first (branch from N messages ago)."""
    parts = argument.split()
    if not parts:
        raise ValueError("Usage: /fork <name> [messages-back]")
    name = parts[0]
    if len(parts) == 1:
        return name, None
    try:
        back = int(parts[1])
    except ValueError:
        raise ValueError(f"'{parts[1]}' isn't a number of messages to go back.") from None
    if back < 0:
        raise ValueError("messages-back must be 0 or more.")
    return name, max(0, len(session.messages) - back)


def parse_rewind_argument(argument: str) -> int:
    """'/rewind <messages-back>' -> how many of the current session's messages to
    drop (and archive — see Session.rewind())."""
    parts = argument.split()
    if not parts:
        raise ValueError("Usage: /rewind <messages-back>")
    try:
        back = int(parts[0])
    except ValueError:
        raise ValueError(f"'{parts[0]}' isn't a number of messages to go back.") from None
    if back <= 0:
        raise ValueError("messages-back must be more than 0 (use /new to clear everything).")
    return back


def parse_clone_argument(argument: str) -> str:
    """'/clone <name>' -> new session name. Unlike /fork, clone always takes the whole
    active branch, so there's no messages-back argument to parse."""
    name = argument.split()[0] if argument.split() else ""
    if not name:
        raise ValueError("Usage: /clone <name>")
    return name


def format_tree(nodes: list[dict], current: str) -> str:
    """Render `Session.tree()`'s flat nodes as an indented tree, roots (sessions with no
    parent, or whose parent no longer exists) first, each node's fork/clone point and
    message count alongside it, and `current` marked. Orphaned forks of a deleted parent
    are listed as their own roots rather than dropped."""
    by_name = {n["name"]: n for n in nodes}
    children: dict[str | None, list[dict]] = {}
    for node in nodes:
        parent = node["parent"] if node["parent"] in by_name else None
        children.setdefault(parent, []).append(node)
    for siblings in children.values():
        siblings.sort(key=lambda n: n["mtime"])

    lines: list[str] = []

    def describe(node: dict) -> str:
        detail = f"{node['messages']} message(s)"
        if node["relation"]:
            detail = f"{node['relation']} @ {node['at']} · {detail}"
        marker = "  ← current" if node["name"] == current else ""
        return f"{node['name']} ({detail}){marker}"

    def walk(parent: str | None, prefix: str | None) -> None:
        siblings = children.get(parent, [])
        for i, node in enumerate(siblings):
            last = i == len(siblings) - 1
            if prefix is None:
                # Root level: printed flat, so its children start with no indent either.
                lines.append(describe(node))
                child_prefix = ""
            else:
                branch = "└─ " if last else "├─ "
                lines.append(f"{prefix}{branch}{describe(node)}")
                child_prefix = prefix + ("   " if last else "│  ")
            if node.get("summary"):
                lines.append(f'{child_prefix}   "{node["summary"]}"')
            walk(node["name"], child_prefix)

    walk(None, None)
    return "\n".join(lines) if lines else "No sessions in this workspace yet."


def format_sessions(nodes: list[dict], current: str | None = None, limit: int = 30) -> str:
    """Saved sessions, most recent first: name, when it last changed, how many messages, and
    how it starts (for /resume and `quark sessions list`)."""
    import time as _time

    nodes = sorted(nodes, key=lambda n: n.get("mtime") or 0, reverse=True)
    lines = []
    for node in nodes[:limit]:
        when = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(node["mtime"])) if node.get("mtime") else "?"
        mark = "* " if node["name"] == current else "  "
        title = node.get("title") or "(empty)"
        lines.append(f"{mark}{node['name']}  ·  {when}  ·  {node.get('messages', 0)} msg  ·  {title}")
    if len(nodes) > limit:
        lines.append(f"  … and {len(nodes) - limit} more")
    return "\n".join(lines) if lines else "No saved sessions."


def format_status(agent) -> str:
    """'~12,345 tokens (62%) · $0.0421' (or as much of that as is known): the live
    token/context/cost readout shown in the TUI's header subtitle."""
    estimated = "~" if agent.context_is_estimated() else ""
    parts = [f"{estimated}{agent.context_tokens():,} tokens"]
    fraction = agent.context_fraction()
    if fraction is not None:
        parts[-1] += f" ({min(999, round(fraction * 100))}%)"
    cost = agent.session_cost()
    if cost is not None:
        parts.append(f"${cost:,.4f}")
    if getattr(getattr(agent, "provider", None), "name", "") == "chatgpt":
        parts.append("Using ChatGPT plan")  # wording from OpenAI's guidelines for this sign-in
    return " · ".join(parts)

READ_DIR_USAGE = "Usage: /read-dir, /read-dir add PATH, /read-dir remove PATH"


def read_dir_command(roots: ReadRoots, argument: str) -> str:
    """/read-dir: list, add or remove read-only directories for this session."""
    action, _, path = argument.strip().partition(" ")
    path = path.strip()
    try:
        if not action:
            if not len(roots):
                return "No read-only directories. Add one with /read-dir add PATH."
            return "Read-only directories:\n" + "\n".join(f"- {root}" for root in roots)
        if action == "add" and path:
            added = roots.add(path)
            return f"Quark can now read {added} (not edit it), from the next message on, for this session."
        if action == "remove" and path:
            return f"Quark can no longer read {roots.remove(path)}."
    except ValueError as exc:
        return f"Error: {exc}"
    return READ_DIR_USAGE


MAX_MODELS_SHOWN = 40


def format_models(models: list[dict], current: str) -> str:
    lines = []
    for number, model in enumerate(models[:MAX_MODELS_SHOWN], start=1):
        extra = f" ({model['context_window']:,} tokens)" if model.get("context_window") else ""
        mark = " <- current" if model["id"] == current else ""
        lines.append(f"{number}. {model['id']}{extra}{mark}")
    if len(models) > MAX_MODELS_SHOWN:
        lines.append(f"... {len(models) - MAX_MODELS_SHOWN} more; use /model NAME")
    return "\n".join(lines) or "No models listed."


def resolve_model(models: list[dict], argument: str) -> str:
    """A model number from the last listing, or a name typed as is."""
    if argument.isdigit() and models:
        index = int(argument) - 1
        if not 0 <= index < len(models):
            raise ValueError(f"No model number {argument}. Run /model to list them.")
        return models[index]["id"]
    return argument


def apply_model(agent, models: list[dict], model: str, provider=None) -> str:
    """Switches the model of `provider` (default: the one in use), adopting the catalog's context
    window and image support. With the duo on there are two to choose from: the history has to fit
    the smaller of their windows."""
    provider = provider or agent.provider
    profiles = getattr(agent, "profiles", None)
    duo = agent.duo if agent.duo_active() else None
    info = next((m for m in models if m["id"] == model), None)
    if info and info.get("images") is False and agent.has_images():
        raise ValueError(
            f"{model} doesn't accept images and this conversation has some; start one with /new first."
        )
    old = provider.model
    provider.model = model
    notes = []
    if not info:
        if models:
            notes.append("not in the provider's catalog, so the configured context window and image settings stay")
    else:
        if info.get("context_window"):
            if profiles is not None and getattr(provider, "profile", None):
                profiles.set_window(provider.profile, info["context_window"])
            if duo is not None:
                apply_context_window(agent, duo.smallest_window())
            elif provider is agent.provider:
                apply_context_window(agent, info["context_window"])
            notes.append(f"context window {info['context_window']:,} tokens (compaction adjusted)")
        if "images" in info:
            provider.supports_images = info["images"]
            notes.append("accepts images" if info["images"] else "doesn't accept images")
        if not info.get("context_window") and "images" not in info:
            notes.append("the catalog doesn't say its context window or image support, so the configured ones stay")
    agent.invalidate_usage()
    agent._checked_server_context = False
    suffix = f" - {', '.join(notes)}" if notes else ""
    return f"Model changed: {old} -> {model}{suffix}"


def model_command(agent, models: list[dict], argument: str) -> tuple[list[dict], str]:
    """/model for the terminal REPL: no argument lists the provider's models, otherwise switches."""
    argument = argument.strip()
    if not argument or argument == "list":
        try:
            models = agent.provider.list_models()
        except Exception as exc:  # noqa: BLE001 - offline or no /models endpoint
            return models, f"Current model: {agent.provider.model}. Couldn't list models ({exc}); use /model NAME."
        return models, f"Current model: {agent.provider.model}\n{format_models(models, agent.provider.model)}\nPick one with /model NUMBER."
    try:
        return models, apply_model(agent, models, resolve_model(models, argument))
    except ValueError as exc:  # unknown number, or images the new model can't take
        return models, f"Error: {exc}"


# -- /context, /rename, /provider, /duo ------------------------------------------------------

CONTEXT_USAGE = "Usage: /context, /context TOKENS (e.g. 64000 or 64k), /context compact TOKENS"


def parse_tokens(text: str) -> int:
    """'64000', '64k', '1m' -> a number of tokens."""
    raw = text.strip().lower().replace("_", "").replace(",", "").replace(".", "")
    factor = 1
    if raw.endswith("k"):
        raw, factor = raw[:-1], 1000
    elif raw.endswith("m"):
        raw, factor = raw[:-1], 1_000_000
    if not raw.isdigit():
        raise ValueError(f"'{text}' isn't a number of tokens.")
    return int(raw) * factor


def apply_context_window(agent, window: int | None) -> None:
    from .compact import threshold_for_window

    if not window:
        return
    agent.context_window = window
    agent.compact_threshold = threshold_for_window(window)
    agent.invalidate_usage()


def context_command(agent, argument: str) -> str:
    """/context: show or change, for this run, the context window Quark plans for."""
    from .compact import threshold_for_window

    words = argument.split()
    try:
        if not words:
            window = getattr(agent, "context_window", None)
            used = agent.context_tokens()
            threshold = agent.compact_threshold
            lines = [
                f"- Context window: {window:,} tokens." if window else "- Context window: not set (Quark uses its default budget).",
                f"- Compaction at: ~{threshold:,} tokens." if threshold > 0 else "- Compaction: off.",
                f"- In use now: {'~' if agent.context_is_estimated() else ''}{used:,} tokens"
                + (f" ({min(999, round(used * 100 / threshold))}% of the budget)." if threshold > 0 else "."),
                "\nChange it with /context TOKENS (this run only; context_window in ~/.quark/config.json keeps it).",
            ]
            return "\n".join(lines)
        if words[0] in ("compact", "threshold") and len(words) == 2:
            value = parse_tokens(words[1])
            agent.compact_threshold = value
            agent.invalidate_usage()
            return f"Compaction now at ~{value:,} tokens." if value else "Compaction turned off for this run."
        if len(words) == 1:
            window = parse_tokens(words[0])
            if window < 2000:
                raise ValueError("That's too small for a context window (at least 2000 tokens).")
            apply_context_window(agent, window)
            return (
                f"Context window set to {window:,} tokens for this run: Quark compacts history at "
                f"~{threshold_for_window(window):,}."
            )
    except ValueError as exc:
        return f"Error: {exc}"
    return CONTEXT_USAGE


def rename_command(agent, argument: str) -> str:
    """/rename NEW-NAME: renames the open session (its file, its forks' links)."""
    name = argument.strip()
    if not name or len(name.split()) != 1:
        return "Usage: /rename NEW-NAME (letters, numbers, '-', '_' and '.')"
    try:
        agent.session.load()  # follows a rename made elsewhere since the last turn
        old = agent.session.name
        agent.session.rename(name)
    except (ValueError, FileExistsError, FileNotFoundError) as exc:
        return f"Error: {exc}"
    return f"Session renamed: {old} -> {agent.session.name}"


def _profiles(agent):
    from .routing import Profiles

    if getattr(agent, "profiles", None) is None:
        agent.profiles = Profiles(agent.provider, getattr(agent, "context_window", None))
    return agent.profiles


def _point_side_agents_at(agent, provider) -> None:
    tool = agent.tools.get("spawn_agent")
    if tool is not None and hasattr(tool, "provider"):
        tool.provider = provider


def provider_command(agent, argument: str) -> str:
    """/provider lists the profiles; /provider NAME switches every turn to that profile
    (and pauses the duo)."""
    from .routing import ProfileError

    name = argument.strip()
    try:
        profiles = _profiles(agent)
    except ProfileError as exc:
        return f"Error: {exc}"
    action, _, rest = name.partition(" ")
    if action in ("add", "remove", "rm", "delete", "test"):
        return _provider_setup_command(agent, profiles, action, rest.strip())
    current = getattr(agent.provider, "profile", None)
    if not name or name == "list":
        lines = ["Profiles (from ~/.quark/config.json, plus main = how Quark was started):\n"]
        for profile in profiles.names():
            mark = "  <- current" if profile == current and not agent.duo_active() else ""
            window = profiles.window(profile)
            extra = f", {window:,} tokens" if window else ""
            lines.append(f"- {profile}: {profiles.describe(profile)}{extra}{mark}")
        if agent.duo_active():
            lines.append(f"\nThe duo is on (worker {agent.duo.worker_name}, expert {agent.duo.expert_name}); /provider NAME turns it off.")
        lines.append(
            "\nSwitch with /provider NAME. Add one with /provider add NAME PROVIDER [URL] [MODEL] "
            "(or /profiles for a guided setup), test it with /provider test NAME, delete it with /provider remove NAME."
        )
        return "\n".join(lines)
    try:
        provider = profiles.get(name)
    except (ProfileError, ValueError, RuntimeError) as exc:
        return f"Error: {exc}"
    if agent.has_images() and getattr(provider, "supports_images", True) is False:
        return f"Error: {provider.model} doesn't accept images and this conversation has some."
    was_duo = agent.duo_active()
    if was_duo:
        agent.duo.enabled = False
    agent.provider = provider
    agent._checked_server_context = False
    apply_context_window(agent, profiles.window(name))
    agent.invalidate_usage()
    _point_side_agents_at(agent, provider)
    note = " The duo is off; /duo on brings it back." if was_duo else ""
    return f"Now using profile {name}: {profiles.describe(name)}.{note}"


PROVIDER_ADD_USAGE = (
    "Usage: /provider add NAME PROVIDER [URL] [MODEL] [--context TOKENS] [--key-env VAR], e.g.\n"
    "/provider add strata custom http://127.0.0.1:8080/v1\n"
    "/provider add glm ollama glm-5.3-flash:cloud --context 128k"
)


def _provider_setup_command(agent, profiles, action: str, argument: str) -> str:
    from .profile_setup import probe, remove_profile, save_profile
    from .routing import ProfileError

    words = argument.split()
    try:
        if action == "test":
            if len(words) != 1:
                return "Usage: /provider test NAME"
            if words[0] not in profiles.specs:
                raise ProfileError(f"No saved profile named '{words[0]}'")
            result = probe(profiles.specs[words[0]])
            text = _describe_probe(words[0], result)
            if result.get("base_url"):
                # Found on the Windows host from WSL: keep the address that works.
                save_profile(words[0], {**profiles.specs[words[0]], "base_url": result["base_url"]})
                profiles.reload()
                text += f"\n{result['note']} The profile now uses that address."
            return text
        if action in ("remove", "rm", "delete"):
            if len(words) != 1:
                return "Usage: /provider remove NAME"
            if agent.duo_active() and words[0] in (agent.duo.worker_name, agent.duo.expert_name):
                raise ProfileError(f"'{words[0]}' is in use by the duo; change it with /duo worker|expert first")
            if getattr(agent.provider, "profile", None) == words[0]:
                raise ProfileError(f"'{words[0]}' is the profile in use; switch with /provider main first")
            remove_profile(words[0])
            profiles.reload()
            return f"Profile {words[0]} removed."
        # add
        context = key_env = None
        positional = []
        i = 0
        while i < len(words):
            if words[i] in ("--context", "--key-env") and i + 1 < len(words):
                if words[i] == "--context":
                    context = parse_tokens(words[i + 1])
                else:
                    key_env = words[i + 1]
                i += 2
                continue
            positional.append(words[i])
            i += 1
        if len(positional) < 2:
            return PROVIDER_ADD_USAGE
        name, provider = positional[0], positional[1].lower()
        url = next((w for w in positional[2:] if "://" in w), None)
        model = next((w for w in positional[2:] if "://" not in w), None)
        spec = {"provider": provider, "base_url": url, "model": model, "context_window": context, "api_key_env": key_env}
        if provider == "ollama" and not url:
            spec["base_url"] = None
        note = ""
        if not model:
            result = probe(spec)
            models = result["models"]
            if not result["ok"]:
                raise ProfileError(f"Couldn't reach it to find its model: {result['error']}")
            if result.get("base_url"):
                spec["base_url"] = result["base_url"]
                note = f" ({result['note']})"
            if len(models) == 1:
                spec["model"] = models[0]["id"]
                if not context and models[0].get("context_window"):
                    spec["context_window"] = models[0]["context_window"]
                note += " (the server's only model)"
            elif models:
                listing = "\n".join(f"- {m['id']}" for m in models[:20])
                return f"That server has {len(models)} models; add the one you want at the end:\n{listing}"
        saved = save_profile(name, spec)
        profiles.reload()
        window = f", {saved['context_window']:,} tokens" if saved.get("context_window") else ""
        return (
            f"Profile {name} saved: {saved['provider']} · {saved.get('model') or 'default model'}{note}{window}. "
            f"Use it with /provider {name}, or as the duo's worker with /duo worker {name}."
        )
    except (ProfileError, ValueError, RuntimeError) as exc:
        return f"Error: {exc}"


def _describe_probe(name: str, result: dict) -> str:
    if not result["ok"]:
        return f"Profile {name}: not working: {result['error']}"
    models = result["models"]
    if not models:
        return f"Profile {name}: the server answers (it doesn't list its models)."
    shown = ", ".join(m["id"] for m in models[:8]) + (f" and {len(models) - 8} more" if len(models) > 8 else "")
    return f"Profile {name}: working. Models: {shown}."


DUO_USAGE = "Usage: /duo, /duo on|off, /duo worker PROFILE, /duo expert PROFILE, /duo review on|off, /duo save"


def duo_command(agent, argument: str) -> str:
    """/duo: show or change the worker/expert pair."""
    from .routing import Duo, ProfileError, load_duo_settings

    words = argument.split()
    try:
        profiles = _profiles(agent)
        duo = agent.duo
        if duo is None:
            settings = load_duo_settings()
            if not words or words[0] == "on":
                if not settings.get("worker"):
                    return (
                        "The duo isn't set up. Add a profile for the local model under \"profiles\" in "
                        "~/.quark/config.json and \"duo\": {\"worker\": \"PROFILE\"}, or run /duo worker PROFILE."
                    )
            if words and words[0] == "worker" and len(words) == 2:
                settings["worker"] = words[1]
            elif words and words[0] == "expert" and len(words) == 2:
                if not settings.get("worker"):
                    return "Choose the worker first: /duo worker PROFILE."
                settings["expert"] = words[1]
            elif words and words[0] not in ("on",):
                return "The duo isn't on. Start it with /duo worker PROFILE (or /duo on once it's in the config)."
            settings["enabled"] = True
            duo = Duo.from_settings(profiles, settings)
            agent.attach_duo(duo)
        elif not words:
            return duo.summary()
        elif words == ["on"]:
            duo.enabled = True
            duo.worker_down_until = 0.0
            agent.attach_duo(duo)
        elif words == ["off"]:
            duo.enabled = False
            return f"Duo off: every turn now goes to {agent.provider.model}. /duo on brings it back."
        elif words[0] in ("worker", "expert") and len(words) == 2:
            old = duo.worker_name if words[0] == "worker" else duo.expert_name
            setattr(duo, f"{words[0]}_name", words[1])
            try:
                duo.check()
                profiles.get(words[1])
            except (ProfileError, ValueError, RuntimeError):
                setattr(duo, f"{words[0]}_name", old)
                raise
            if duo.enabled:
                agent.attach_duo(duo)
        elif words == ["save"]:
            from .profile_setup import save_duo

            save_duo(duo.worker_name, duo.expert_name, duo.enabled)
            return f"Saved to ~/.quark/config.json: worker {duo.worker_name}, expert {duo.expert_name}, {'on' if duo.enabled else 'off'}."
        elif words[0] == "review" and len(words) == 2 and words[1] in ("on", "off"):
            duo.review = "edits" if words[1] == "on" else "off"
            return f"Expert review of the worker's edits: {words[1]}."
        else:
            return DUO_USAGE
    except (ProfileError, ValueError, RuntimeError) as exc:
        return f"Error: {exc}"
    window = duo.smallest_window()
    apply_context_window(agent, window)
    _point_side_agents_at(agent, duo.worker)
    return duo.summary()


def equipo_command(agent, argument: str) -> str | None:
    """/equipo lists the team's roles, /equipo init copies them to .agents/agents/; None for
    /equipo TASK, which is a message for the agent (see team.py)."""
    from .team import team_command

    return team_command(agent, argument)


def hooks_command(agent, argument: str) -> str:
    """/hooks lists the configured hooks; /hooks trust approves the project's own."""
    from .hooks import hooks_command as run

    return run(agent, argument)


def mcp_command(agent, argument: str = "") -> str:
    """/mcp: each MCP server Quark knows about and how it is doing in this session."""
    from . import config
    from .mcp_catalog import load_configured

    manager = getattr(agent, "mcp", None)
    mode = getattr(agent, "mcp_mode", "off")
    configured = load_configured(config.MCP_CONFIG_PATH)
    names = list(configured)
    if manager is not None:
        names += [name for name in [*manager.tool_counts, *manager.failed] if name not in names]
    manage = "Add one with `quark mcp add NAME -- COMMAND ARGS` (or `--url URL`), remove it with `quark mcp remove NAME`."
    if not names:
        return f"No MCP servers configured. {manage}"
    if manager is None or mode == "off":
        return (
            f"MCP is off in this session, so these aren't running: {', '.join(names)}. "
            "Start Quark with `--mcp-mode ask` (or `auto`) to use them."
        )
    lines = [f"MCP servers (mode {mode}):"]
    for name in names:
        if name in manager.tool_counts:
            count = manager.tool_counts[name]
            state = f"running, {count} tool{'s' if count != 1 else ''}"
        elif name in manager.failed:
            state = f"failed to start: {manager.failed[name][:200]}"
        else:
            state = "added after Quark started: restart Quark to use it"
        if name not in configured:
            state += " (from a plugin or the editor)" if name in manager.tool_counts or name in manager.failed else ""
        lines.append(f"- {name}: {state}")
    lines += ["", manage]
    return "\n".join(lines)


def diff_command(agent, argument: str = "") -> str:
    from .checkpoints import last_turn_diff

    return last_turn_diff(agent)


def task_command(agent, argument: str = "") -> str:
    """/task WHAT starts a background Momentum task on its own branch; /task alone lists them."""
    from pathlib import Path

    from . import tasks

    workspace = Path(getattr(agent, "workspace", None) or Path.cwd())
    try:
        if not argument.strip():
            return tasks_command(agent)
        # The same model as this conversation: the options Quark was started with, or the
        # profile switched to since.
        options = list(getattr(agent, "launch_options", None) or [])
        profile = getattr(agent.provider, "profile", None)
        if profile and profile != "main":
            options = ["--profile", profile]
        task = tasks.start(workspace, argument, None, options)
    except tasks.TaskError as exc:
        return f"Error: {exc}"
    lines = [f"Started task {task['name']} on branch {task['branch']}. /tasks shows how it goes."]
    if task.get("copied"):
        lines.append(f"It starts from your {task['copied']} uncommitted files too; yours stay as they are.")
    if tasks._shell_mode(options) == "ask":
        lines.append("Nobody can approve its commands while it runs: those that run in the sandbox go ahead, the rest are refused.")
    return "\n".join(lines)


def tasks_command(agent, argument: str = "") -> str:
    """/tasks lists this project's background tasks; /tasks NAME shows one."""
    from pathlib import Path

    from . import tasks

    workspace = Path(getattr(agent, "workspace", None) or Path.cwd())
    try:
        top = tasks.repo_top(workspace)
        if argument.strip():
            return tasks.describe(tasks.load(top, argument.strip()))
        found = tasks.all_tasks(top)
    except tasks.TaskError as exc:
        return f"Error: {exc}"
    if not found:
        return "No background tasks yet. Start one with /task WHAT TO DO."
    lines = ["Background tasks (`quark task merge|discard NAME` in a terminal; /tasks NAME for one):"]
    for task in found[:20]:
        status = tasks.status_of(task)
        files = f", {len(task.get('files') or [])} files" if status == "done" else ""
        lines.append(f"- {task['name']}: {status}{files} · {task['prompt'][:60]}")
    return "\n".join(lines)


def export_command(agent, argument: str = "") -> str:
    from pathlib import Path

    from .export import export_command as write_export

    return write_export(agent.session, argument, Path(getattr(agent, "workspace", None) or Path.cwd()))


def share_command(agent, argument: str = "") -> str:
    """/share [PATH]: the conversation as one web page to send to someone, secrets hidden."""
    from pathlib import Path

    from .export import export_command as write_export

    return write_export(agent.session, argument, Path(getattr(agent, "workspace", None) or Path.cwd()), "html")


BUILTIN_COMMANDS = {
    "context": context_command,
    "hooks": hooks_command,
    "equipo": equipo_command,
    "team": equipo_command,
    "rename": rename_command,
    "provider": provider_command,
    "profiles": lambda agent, argument: provider_command(agent, ""),
    "duo": duo_command,
    "memory": memory_command,
    "diff": diff_command,
    "mcp": mcp_command,
    "export": export_command,
    "share": share_command,
    "task": task_command,
    "tasks": tasks_command,
}


def run_builtin_command(agent, text: str) -> str | None:
    """Runs /context, /hooks, /rename, /provider, /duo, /memory or /equipo (shared by every front end); None when
    `text` is something else, including `/equipo TASK`."""
    if not text.startswith("/"):
        return None
    name, _, argument = text[1:].partition(" ")
    handler = BUILTIN_COMMANDS.get(name.lower())
    if handler is None:
        return None
    return handler(agent, argument.strip())


def is_routed_message(text: str) -> bool:
    """`/expert ...` and `/worker ...` are messages for the agent (the duo routes them), and so
    is `/equipo TASK` (the team runs it)."""
    from .team import team_task

    head = text.strip().split(" ", 1)[0].lower()
    return head in ("/expert", "/worker") or team_task(text) is not None


def apply_saved_duo(agent) -> str:
    """Puts the duo saved in ~/.quark/config.json into effect now (or turns it off when none
    is saved or it's disabled). Returns the summary or a short note."""
    from .routing import Duo, load_duo_settings

    profiles = _profiles(agent)
    profiles.reload()
    settings = load_duo_settings()
    if not settings.get("worker") or settings.get("enabled", True) is False:
        if agent.duo is not None:
            agent.duo.enabled = False
        return "Duo off."
    return start_duo(agent, Duo.from_settings(profiles, settings))


def start_duo(agent, duo) -> str:
    """Puts `duo` in charge of this conversation from the next turn on."""
    if agent.duo is not None:
        duo.stats = agent.duo.stats
    agent.attach_duo(duo)
    apply_context_window(agent, duo.smallest_window())
    _point_side_agents_at(agent, duo.worker)
    return duo.summary()


USER_SHELL_TIMEOUT = 300
MAX_SHELL_CONTEXT = 10_000  # characters of a `!command`'s output that go to the model


def run_user_shell(agent, command: str, cancel=None) -> str:
    """`!command`: runs what the user typed in the workspace, as they would in their own
    terminal (no approval: they typed it; no sandbox). Returns its output and exit code."""
    from pathlib import Path

    from .tools.approval import approve_all
    from .tools.cancel import current_cancel
    from .tools.shell import RunShellTool

    shell = RunShellTool(
        Path(getattr(agent, "workspace", None) or Path.cwd()),
        confirm=approve_all,
        evidence=agent.tools.evidence,
    )
    token = current_cancel.set(cancel)
    try:
        return shell.run(command, timeout=USER_SHELL_TIMEOUT)
    finally:
        current_cancel.reset(token)


_COMMAND_OUTPUT = re.compile(
    r'<command_output ran_by="user" command="([^"]*)">\n(.*?)\n</command_output>\n'
    r"\(I ran that command myself; its output is above\.\)\n*",
    re.S,
)


def readable_command_output(content: str) -> str:
    """A user message as a person should see it again: each `!command` block (see
    shell_context) shown as the command and its output in a code block, without the tags."""
    import html

    def show(match: re.Match) -> str:
        output = match.group(2)
        fence = "~~~~" if "```" in output else "```"
        return f"{fence}\n$ {html.unescape(match.group(1))}\n{output}\n{fence}\n\n"

    return _COMMAND_OUTPUT.sub(show, content)


def shell_context(command: str, output: str) -> str:
    """How a `!command` and its output reach the model: in front of the user's next message,
    tagged so lists of conversations still show the user's own words as the title."""
    if len(output) > MAX_SHELL_CONTEXT:
        output = output[:MAX_SHELL_CONTEXT] + "\n[output cut]"
    quoted = command.replace("&", "&amp;").replace('"', "&quot;")
    return (
        f'<command_output ran_by="user" command="{quoted}">\n{output}\n</command_output>\n'
        "(I ran that command myself; its output is above.)\n\n"
    )
