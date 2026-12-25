"""Permission rules: allow or deny a kind of request by pattern, per project, without asking.

    {"allow": ["run_shell(pytest*)", "edit_file(src/**)"], "deny": ["run_shell(rm *)", "mcp(github.*)"]}

A rule is `TOOL(PATTERN)`: TOOL is a tool's name (`run_shell`, `edit_file`, `write_file`,
`delete_file`, `delete_directory`, `spawn_agent`, `load_skill`...), `mcp` for any MCP tool,
`files` for any tool that changes files, or `*`; PATTERN is a shell-style wildcard (`*`, `?`,
`[...]`) matched against the command (run_shell), the path (file tools), `server.tool` (MCP) or
the name (skills, agents). A rule without parentheses matches everything that tool does, and a pattern ending in ` *` also
matches without anything after it (`run_shell(git status *)` matches `git status`).

Where they come from, for a project (its folder):

- **Yours**: ~/.quark/permissions.json, under "projects" → the folder (and "allow"/"deny" at the
  top level for every project). Edited with `quark permissions` or in the web's Settings.
- **The project's own**: .quark/permissions.json in the folder, which comes with the repository.
  Its **deny** rules always count. Its **allow** rules count only once you accept them
  (`quark permissions trust`, or Settings): a repository you clone mustn't be able to give itself
  permissions. Acceptance is for that exact file: if it changes, it has to be accepted again.

Deny wins over allow. A shell command with several parts (`a && b`, `a | b`, `$(...)`, ...) is
allowed by a rule only if every part is, and denied if any part is. Rules also apply with
--shell-mode auto / --edit-mode auto: a deny rule still refuses.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import threading
from pathlib import Path

from . import config

FILE_TOOLS = frozenset({"write_file", "edit_file", "delete_file", "delete_directory"})
PATH_TOOLS = FILE_TOOLS | {"read_file"}
RULE = re.compile(r"^\s*([A-Za-z0-9_.*-]+)\s*(?:\((.*)\))?\s*$", re.S)
# Splits a shell command into the commands it runs. Anything that can hide one command inside
# another (substitution, redirection into a process) counts as a separator, so a rule allowing
# `pytest*` doesn't allow `pytest; rm -rf ~` or `pytest $(curl ...)`.
# The `&` of a redirection (`2>&1`, `&>`) separates nothing.
# Options with which a harmless-looking command runs another one or deletes files.
RUNS_THROUGH_OPTIONS = re.compile(
    r"^\s*(?:find\b.*?\s(-(?:exec|execdir|ok|okdir|delete|fprint0?|fprintf|fls))\b"
    r"|(xargs)\b"
    r"|git\b.*?\s(-c|--config-env|--exec-path)[\s=])"
)
SHELL_SEPARATORS = re.compile(r"&&|\|\||[;|\n]|(?<![<>])&(?!>)|\$\(|`|<\(|>\(|\)")


def user_path() -> Path:
    return config.CONFIG_DIR / "permissions.json"


def project_path(workspace: Path) -> Path:
    return Path(workspace) / ".quark" / "permissions.json"


def parse_rule(rule: str) -> tuple[str, str] | None:
    """`run_shell(pytest*)` -> ("run_shell", "pytest*"); `mcp` -> ("mcp", "*"); bad -> None."""
    match = RULE.match(rule if isinstance(rule, str) else "")
    if not match:
        return None
    pattern = match.group(2)
    return match.group(1), (pattern.strip() if pattern is not None and pattern.strip() else "*")


def _tool_matches(rule_tool: str, tool: str, kind: str) -> bool:
    if rule_tool in ("*", tool):
        return True
    if rule_tool == "mcp":
        return kind == "mcp"
    if rule_tool == "files":
        return tool in FILE_TOOLS
    return fnmatch.fnmatchcase(tool, rule_tool)


def shell_parts(command: str) -> list[str]:
    return [part.strip() for part in SHELL_SEPARATORS.split(command or "") if part.strip()]


# What a command writes with `>`: a file anywhere, whatever the command is. `2>&1`, `>&2` and
# `> /dev/null` write nowhere new.
_HARMLESS_REDIRECT = re.compile(r"^\d*>{1,2}\s*(?:&\d+|&-|/dev/null\b)")


def writes_to_a_file(command: str) -> bool:
    """Whether the command sends output to a file (`>`, `>>`, `&>`, `tee` excepted) outside
    quotes. An allow rule says which command may run, not where it may write: `git status *`
    mustn't let `git status > ~/.bashrc` through without asking."""
    quote = None
    i = 0
    text = command or ""
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch == "\\":
            i += 2
            continue
        elif ch in "'\"":
            quote = ch
        elif ch == ">":
            start = i
            while start > 0 and text[start - 1].isdigit():
                start -= 1
            if not _HARMLESS_REDIRECT.match(text[start:]):
                return True
            i += 1
            while i < len(text) and text[i] == ">":
                i += 1
            continue
        i += 1
    return False


_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*$")
_WRAPPERS = frozenset({"command", "builtin", "exec", "env", "nohup", "time", "sudo", "doas", "nice", "stdbuf"})
_WRAPPER_VALUES = frozenset({"-u", "-g", "-n", "-o", "-e", "-i", "-C", "-U"})  # options that take a value


def command_forms(part: str) -> list[str]:
    """The part as written, and as a deny rule should see it too: without `VAR=value` in front,
    wrappers such as `env`, `command` or `sudo` (and their options), a leading backslash, or the
    folder of the program (`/bin/rm` is `rm`). `run_shell(rm *)` then also refuses
    `X=1 /bin/rm -rf x` and `sudo -u root rm x`."""
    words = part.split()
    i = 0
    while i < len(words):
        if _ASSIGNMENT.match(words[i]):
            i += 1
        elif words[i] in _WRAPPERS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 2 if words[i] in _WRAPPER_VALUES else 1
        else:
            break
    words = words[i:]
    if not words:
        return [part]
    head = words[0].lstrip("\\")
    if "/" in head and not head.endswith("/"):
        head = head.rsplit("/", 1)[1]
    plain = " ".join([head, *words[1:]])
    return [part] if plain == part else [part, plain]


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _rules_in(data: dict) -> dict[str, list[str]]:
    found = {}
    for key in ("allow", "deny"):
        items = data.get(key) if isinstance(data, dict) else None
        found[key] = [r for r in items or [] if isinstance(r, str) and parse_rule(r) is not None]
    return found


def file_hash(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


class Rules:
    """The rules for one project, read again when either file changes."""

    def __init__(self, workspace: Path):
        self.workspace = Path(workspace).expanduser().resolve()
        self.lock = threading.Lock()
        self._stamp: tuple | None = None
        self._cached: dict | None = None

    # -- reading

    def _files_stamp(self) -> tuple:
        stamps = []
        for path in (user_path(), project_path(self.workspace)):
            try:
                info = path.stat()
                stamps.append((str(path), info.st_mtime_ns, info.st_size))
            except OSError:
                stamps.append((str(path), None, None))
        return tuple(stamps)

    def current(self) -> dict:
        """{"user": {allow, deny}, "everywhere": {allow, deny}, "project": {allow, deny},
        "project_trusted": bool, "project_file": path or None}."""
        with self.lock:
            stamp = self._files_stamp()
            if stamp == self._stamp and self._cached is not None:
                return self._cached
            mine = _read_json(user_path())
            projects = mine.get("projects") if isinstance(mine.get("projects"), dict) else {}
            entry = projects.get(str(self.workspace)) or {}
            project_file = project_path(self.workspace)
            if project_file.resolve() == user_path().resolve():
                # The project is your home folder: that file is yours, not the project's.
                theirs, digest = {}, None
            else:
                theirs, digest = _read_json(project_file), file_hash(project_file)
            trusted = mine.get("trusted") if isinstance(mine.get("trusted"), dict) else {}
            self._cached = {
                "user": _rules_in(entry if isinstance(entry, dict) else {}),
                "everywhere": _rules_in(mine),
                "project": _rules_in(theirs),
                "project_trusted": digest is not None and trusted.get(str(self.workspace)) == digest,
                "project_file": str(project_file) if digest is not None else None,
            }
            self._stamp = stamp
            return self._cached

    def effective(self) -> tuple[list[str], list[str]]:
        """(allow, deny): what counts now."""
        now = self.current()
        allow = now["user"]["allow"] + now["everywhere"]["allow"]
        if now["project_trusted"]:
            allow += now["project"]["allow"]
        deny = now["user"]["deny"] + now["everywhere"]["deny"] + now["project"]["deny"]
        return allow, deny

    # -- deciding

    def decide(self, tool: str, subject: str, kind: str = "") -> tuple[str, str] | None:
        """("allow" | "deny", the rule that decided), or None: ask as usual."""
        allow, deny = self.effective()
        guarded = False
        if tool in PATH_TOOLS:
            subject, guarded = self._path(subject)
            guarded = guarded and tool in FILE_TOOLS
        parts = shell_parts(subject) if tool == "run_shell" else [subject]
        if not parts:
            parts = [""]
        for rule in deny:
            forms = [form for part in parts for form in command_forms(part)] if tool == "run_shell" else parts
            if any(self._matches(rule, tool, form, kind) for form in forms):
                return "deny", rule
        if tool == "run_shell" and writes_to_a_file(subject):
            return None  # where it writes is asked about, whatever rule allows the command
        if guarded:
            # A change to a permissions file is always asked: no rule may let the agent give
            # itself permissions.
            return None
        if tool == "run_shell" and len(parts) > 1:
            # Every part must be allowed, each by some rule.
            chosen = []
            for part in parts:
                rule = next((r for r in allow if self._allows(r, tool, part, kind)), None)
                if rule is None:
                    return None
                chosen.append(rule)
            return "allow", ", ".join(dict.fromkeys(chosen))
        for rule in allow:
            if self._allows(rule, tool, parts[0], kind):
                return "allow", rule
        return None

    @classmethod
    def _allows(cls, rule: str, tool: str, subject: str, kind: str) -> bool:
        """An allow rule's match, except that a command that runs or deletes through its own
        options (`find -exec`, `find -delete`, `xargs`, `git -c`) is allowed only by a rule that
        names that option too: `find *`, saved for a search, mustn't let `find -exec rm` through."""
        if not cls._matches(rule, tool, subject, kind):
            return False
        if tool != "run_shell":
            return True
        found = RUNS_THROUGH_OPTIONS.search(subject)
        if found is None:
            return True
        parsed = parse_rule(rule)
        option = next(group for group in found.groups() if group)
        return parsed is not None and option in parsed[1]

    def _path(self, subject: str) -> tuple[str, bool]:
        """The path as rules see it (relative to the project, with /, when inside it), and
        whether it is a permissions file."""
        raw = Path(subject).expanduser()
        full = raw if raw.is_absolute() else self.workspace / raw
        try:
            full = full.resolve()
        except OSError:
            pass
        guarded = full == user_path().resolve() or (
            full.name == "permissions.json" and full.parent.name == ".quark"
        )
        try:
            return full.relative_to(self.workspace).as_posix(), guarded
        except ValueError:
            return full.as_posix(), guarded

    @staticmethod
    def _matches(rule: str, tool: str, subject: str, kind: str) -> bool:
        parsed = parse_rule(rule)
        if parsed is None:
            return False
        rule_tool, pattern = parsed
        if not _tool_matches(rule_tool, tool, kind):
            return False
        # `git status *` also matches plain `git status`.
        return fnmatch.fnmatchcase(subject, pattern) or (
            pattern.endswith(" *") and fnmatch.fnmatchcase(subject, pattern[:-2])
        )

    # -- changing (your rules only)

    def _edit_user(self, change) -> None:
        path = user_path()
        data = _read_json(path)
        change(data)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temporary, path)
        with self.lock:
            self._stamp = None

    def add(self, kind: str, rule: str, everywhere: bool = False) -> None:
        if kind not in ("allow", "deny"):
            raise ValueError("A rule is allow or deny.")
        if parse_rule(rule) is None:
            raise ValueError(f"Not a rule: {rule!r}. Write it as TOOL(PATTERN), e.g. run_shell(pytest*).")
        rule = rule.strip()

        def change(data: dict) -> None:
            if everywhere:
                target = data
            else:
                projects = data.setdefault("projects", {})
                target = projects.setdefault(str(self.workspace), {})
            items = target.setdefault(kind, [])
            if rule not in items:
                items.append(rule)
            other = target.get("deny" if kind == "allow" else "allow") or []
            if rule in other:
                other.remove(rule)

        self._edit_user(change)

    def remove(self, rule: str) -> bool:
        removed = []

        def change(data: dict) -> None:
            entry = (data.get("projects") or {}).get(str(self.workspace)) or {}
            for target in (entry, data):
                for kind in ("allow", "deny"):
                    items = target.get(kind) if isinstance(target, dict) else None
                    if isinstance(items, list) and rule in items:
                        items.remove(rule)
                        removed.append(rule)

        self._edit_user(change)
        return bool(removed)

    def trust(self, accept: bool = True) -> str | None:
        """Accepts (or stops accepting) the project's own allow rules, as the file is now."""
        digest = file_hash(project_path(self.workspace))

        def change(data: dict) -> None:
            trusted = data.setdefault("trusted", {})
            if accept and digest is not None:
                trusted[str(self.workspace)] = digest
            else:
                trusted.pop(str(self.workspace), None)

        self._edit_user(change)
        return digest


# Commands whose first word says little: a rule for them names the second word too.
TWO_WORD = frozenset({
    "git", "npm", "pnpm", "yarn", "npx", "bun", "uv", "pip", "pip3", "python", "python3", "cargo",
    "go", "docker", "podman", "kubectl", "make", "gh", "dotnet", "mvn", "gradle", "./gradlew",
    "poetry", "pipx", "deno", "composer", "bundle", "rake", "terraform", "brew", "apt", "systemctl",
})


# Programs that run whatever code they're given: a rule for them names what they run (the
# script, or `-m module`), never just the program. Code given inline (-c, -e) gets no rule.
INTERPRETERS = frozenset({
    "python", "python3", "py", "node", "bash", "sh", "zsh", "fish", "dash", "ksh", "perl", "ruby",
    "php", "lua", "Rscript", "pwsh", "powershell", "osascript", "tclsh",
})
INLINE_CODE = frozenset({"-c", "-e", "-E", "--eval", "-p", "--print", "-r", "-Command", "-command", "-EncodedCommand"})
# Subcommands that run something else: the rule names that too (`uv run pytest *`).
RUNNING = frozenset({"run", "exec", "x", "dlx", "tool"})


def _rule_head(words: list[str]) -> list[str] | None:
    """The words a suggested rule keeps from a command, or None for no suggestion."""
    first = words[0].rsplit("/", 1)[-1]
    if first in INTERPRETERS or first.startswith(("python3.", "python2")):
        if len(words) == 1:
            return words[:1]
        if words[1] in INLINE_CODE or words[1].startswith("-c") and first.startswith("py"):
            return None
        if words[1] == "-m" and len(words) > 2:
            return words[:3]
        if words[1].startswith("-"):
            return None
        return words[:2]
    if first in ("npx", "bunx", "pnpx"):
        return words[:2] if len(words) > 1 and not words[1].startswith("-") else None
    if first in TWO_WORD and len(words) > 1:
        if words[1].startswith("-"):
            return None  # `git *` would also allow `git -c alias.x='!sh ...' x`
        if words[1] in RUNNING:
            if len(words) == 2:
                return words[:2]
            return words[:3] if not words[2].startswith("-") else None
        return words[:2]
    return words[:1]


def suggest(tool: str, subject: str, kind: str = "", workspace: Path | None = None) -> str | None:
    """A rule that would allow this request and others like it, to offer next to Allow; None
    when there is no sensible one (a compound command, an empty subject)."""
    if tool == "run_shell":
        parts = shell_parts(subject)
        if len(parts) != 1:
            return None
        words = parts[0].split()
        if not words or any(ch in words[0] for ch in "*?[=") or writes_to_a_file(parts[0]):
            return None
        head = _rule_head(words)
        if head is None:
            return None
        return f"run_shell({' '.join(head)}{' *' if len(words) > len(head) else ''})"
    if tool in PATH_TOOLS:
        path = subject
        if workspace is not None:
            path, _ = Rules(workspace)._path(subject)
        folder = path.rsplit("/", 1)[0] if "/" in path else ""
        return f"{tool}({folder}/*)" if folder else f"{tool}({path})"
    if kind == "mcp" and tool != "run_mcp_code":
        return f"mcp({subject})"
    if tool in ("load_skill", "spawn_agent") and subject:
        return f"{tool}({subject})"
    return None


def describe(rules: Rules) -> str:
    """The rules for `quark permissions`."""
    now = rules.current()
    lines = [f"Permission rules for {rules.workspace}:"]

    def block(title: str, found: dict, note: str = "") -> None:
        if not found["allow"] and not found["deny"]:
            return
        lines.append(f"\n{title}{note}")
        lines.extend(f"  allow  {r}" for r in found["allow"])
        lines.extend(f"  deny   {r}" for r in found["deny"])

    block("Yours, for this project (~/.quark/permissions.json):", now["user"])
    block("Yours, for every project:", now["everywhere"])
    if now["project_file"]:
        state = (
            "" if now["project_trusted"] or not now["project"]["allow"]
            else "  [its allow rules don't count until you run `quark permissions trust`]"
        )
        block(f"The project's own ({now['project_file']}):", now["project"], state)
    if len(lines) == 1:
        lines.append("  none. Add one with: quark permissions allow 'run_shell(pytest*)'")
    return "\n".join(lines)
