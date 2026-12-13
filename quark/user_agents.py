"""Named subagents defined in markdown files, in the same format Claude Code and
Antigravity CLI (`agy`) use, so the ones you already wrote for either work in Quark
as they are:

    ---
    name: code-reviewer
    description: Reviews a diff for bugs and security issues. Use after a change.
    tools: Read, Grep, Glob        # optional; omitted = every tool a side agent has
    model: sonnet                  # optional; omitted or "inherit" = the current model
    profile: glm                   # optional (Quark only): a profile from ~/.quark/config.json
    ---
    You are a rigorous code reviewer. ...

The body becomes the side agent's system prompt; `description` is what the main
agent reads to decide when to delegate to it (through `spawn_agent`'s `agent`
argument). Looked up in, first match per name wins:

    .agents/agents/      (workspace; also agy's own location)
    .claude/agents/      (workspace; Claude Code)
    ~/.quark/agents/     (user-wide)
    ~/.claude/agents/    (user-wide, Claude Code)
    ~/.gemini/config/agents/  (user-wide, agy)

Each directory is scanned recursively, and both layouts work: `<name>.md`, or a
`<name>/agent.md` folder (agy). A file without a `description` is skipped, so a
README.md in one of these folders is ignored.

Tool names are mapped from either tool's vocabulary onto Quark's own (Claude Code's
`Read`/`Edit`/`Grep`..., agy's `read_file`/`run_command`..., or Quark's own names).
Fields Quark has no use for (`color`, `permissionMode`, `hooks`, `mainAgent`, ...)
are ignored, as both tools do with fields they don't know."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

MAX_AGENTS = 50
MAX_AGENT_BYTES = 64 * 1024

# Every name a side agent can be given, mapped from Claude Code's, agy's and Quark's own
# vocabularies (matched case-insensitively). Several of these name the same Quark tool.
TOOL_ALIASES: dict[str, list[str]] = {
    # Claude Code
    "read": ["read_file"],
    "write": ["write_file"],
    "edit": ["edit_file"],
    "multiedit": ["edit_file"],
    "notebookedit": ["edit_file"],
    "glob": ["list_dir", "search_files"],
    "grep": ["search_files"],
    "ls": ["list_dir"],
    "websearch": ["web_search"],
    "webfetch": ["web_fetch"],
    "bash": ["run_shell"],
    # agy
    "run_command": ["run_shell"],
    "view_file": ["read_file"],
    "list_directory": ["list_dir"],
    "grep_search": ["search_files"],
    "find_by_name": ["search_files"],
    "search_web": ["web_search"],
    "read_url_content": ["web_fetch"],
    # Quark's own names map to themselves.
    "read_file": ["read_file"],
    "write_file": ["write_file"],
    "edit_file": ["edit_file"],
    "delete_file": ["delete_file"],
    "delete_directory": ["delete_directory"],
    "list_dir": ["list_dir"],
    "search_files": ["search_files"],
    "web_search": ["web_search"],
    "web_fetch": ["web_fetch"],
    "run_shell": ["run_shell"],
}

# Short model names both tools accept, per Quark provider. Anything else that isn't
# "inherit" is passed to the provider as a full model id.
MODEL_ALIASES: dict[str, dict[str, str]] = {
    "anthropic": {
        "sonnet": "claude-sonnet-5-5",
        "opus": "claude-opus-5-5",
        "haiku": "claude-haiku-5-5",
        "fable": "claude-fable-5-2",
    },
    "gemini": {
        "flash": "gemini-2.5-flash",
        "pro": "gemini-2.5-pro",
    },
}
SHORT_MODEL_NAMES = {alias for aliases in MODEL_ALIASES.values() for alias in aliases}


@dataclass
class AgentDefinition:
    name: str
    description: str
    prompt: str
    tools: list[str] | None = None  # as written in the file; None = not restricted
    disallowed_tools: list[str] = field(default_factory=list)
    model: str | None = None
    # A Quark profile (routing.Profiles) to run on: its provider, model and key. `model`, when
    # also set, then picks another model on that profile's provider.
    profile: str | None = None
    max_turns: int | None = None
    path: Path | None = None

    def allowed_tools(self, available: list[str]) -> tuple[list[str], list[str]]:
        """(Quark tool names this agent may use out of `available`, entries of its
        `tools`/`disallowedTools` that don't name any tool Quark has)."""
        unknown: list[str] = []

        def resolve(entries: list[str]) -> set[str]:
            names: set[str] = set()
            for entry in entries:
                mapped = TOOL_ALIASES.get(entry.strip().lower())
                if mapped is None:
                    unknown.append(entry)
                else:
                    names.update(mapped)
            return names

        allowed = set(available) if self.tools is None else resolve(self.tools)
        allowed -= resolve(self.disallowed_tools)
        return [name for name in available if name in allowed], unknown

    def resolve_model(self, provider_name: str) -> str | None:
        """The model id to run this agent with, or None to keep the current one —
        also None for a short name this provider has no equivalent for (e.g. `flash`
        while running on Anthropic)."""
        if not self.model or self.model.lower() == "inherit":
            return None
        alias = self.model.lower()
        if alias in SHORT_MODEL_NAMES:
            return MODEL_ALIASES.get(provider_name, {}).get(alias)
        return self.model


def agent_roots(workspace: Path, user_dir: Path, home: Path | None = None) -> list[Path]:
    home = home if home is not None else Path.home()
    return [
        workspace / ".agents" / "agents",
        workspace / ".claude" / "agents",
        user_dir / "agents",
        home / ".claude" / "agents",
        home / ".gemini" / "config" / "agents",
    ]


def _scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def _list(value: str) -> list[str]:
    """`Read, Grep` or `[Read, Grep]` (a YAML flow list)."""
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return [_scalar(part) for part in value.split(",") if _scalar(part)]


def parse_frontmatter(text: str) -> tuple[dict[str, str | list[str]], str] | None:
    """(fields, body) for a file whose first line is `---`, else None. Handles the
    subset of YAML these files use: `key: value`, `key: a, b`, `key: [a, b]` and
    block lists (`key:` then `- a` lines). Nested mappings (hooks, mcpServers) are
    skipped, since Quark doesn't use them."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return None
    fields: dict[str, str | list[str]] = {}
    current: str | None = None  # the key whose block list we're reading, if any
    for index, raw in enumerate(lines[1:], start=1):
        line = raw.rstrip("\r\n")
        if line.strip() == "---":
            return fields, "".join(lines[index + 1 :])
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] in " \t":
            stripped = line.strip()
            if current is not None and stripped.startswith("- "):
                items = fields.setdefault(current, [])
                if isinstance(items, list):
                    items.append(_scalar(stripped[2:]))
            continue
        key, sep, value = line.partition(":")
        if not sep:
            current = None
            continue
        key = key.strip()
        value = value.split(" #", 1)[0].strip()
        if value:
            fields[key] = value
            current = None
        else:
            current = key
    return None  # never closed: not frontmatter


def _as_list(value: str | list[str] | None) -> list[str] | None:
    if value is None:
        return None
    return value if isinstance(value, list) else _list(value)


def load_agent(path: Path, fallback_name: str) -> AgentDefinition | None:
    try:
        if path.stat().st_size > MAX_AGENT_BYTES:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    parsed = parse_frontmatter(text)
    if parsed is None:
        return None
    fields, body = parsed

    def text_field(key: str) -> str:
        value = fields.get(key)
        return _scalar(value) if isinstance(value, str) else ""

    name = text_field("name") or fallback_name
    description = text_field("description")
    if not description or not name or name.startswith("-") or ":" in name:
        return None
    # agy: `subagent: false` means "only usable as the main agent".
    if text_field("subagent").lower() == "false":
        return None
    max_turns_text = text_field("maxTurns")
    return AgentDefinition(
        name=name,
        description=description,
        prompt=body.strip(),
        tools=_as_list(fields.get("tools")),
        disallowed_tools=_as_list(fields.get("disallowedTools")) or [],
        model=text_field("model") or None,
        profile=text_field("profile") or None,
        max_turns=int(max_turns_text) if max_turns_text.isdigit() and int(max_turns_text) > 0 else None,
        path=path,
    )


def discover_agents(roots: list[Path]) -> list[AgentDefinition]:
    """Valid agent definitions under `roots` (recursively), first match per name
    (case-insensitive) wins, at most MAX_AGENTS."""
    agents: dict[str, AgentDefinition] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.md")):
            if not path.is_file():
                continue
            # agy's folder layout: <name>/agent.md, named after its folder.
            fallback = path.parent.name if path.name == "agent.md" and path.parent != root else path.stem
            agent = load_agent(path, fallback)
            if agent is None or agent.name.lower() in agents:
                continue
            agents[agent.name.lower()] = agent
            if len(agents) >= MAX_AGENTS:
                return list(agents.values())
    return list(agents.values())
