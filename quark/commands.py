from __future__ import annotations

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


def apply_model(agent, models: list[dict], model: str) -> str:
    """Switches the provider's model, adopting the catalog's context window and image support."""
    from .compact import threshold_for_window

    info = next((m for m in models if m["id"] == model), None)
    if info and info.get("images") is False and agent.has_images():
        raise ValueError(
            f"{model} doesn't accept images and this conversation has some; start one with /new first."
        )
    old = agent.provider.model
    agent.provider.model = model
    notes = []
    if not info:
        if models:
            notes.append("not in the provider's catalog, so the configured context window and image settings stay")
    else:
        if info.get("context_window"):
            agent.compact_threshold = threshold_for_window(info["context_window"])
            notes.append(f"context window {info['context_window']:,} tokens (compaction adjusted)")
        if "images" in info:
            agent.provider.supports_images = info["images"]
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
