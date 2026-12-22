"""Memory between sessions: short facts the agent keeps and reads back in every later session.

Two Markdown files, one fact per line (`- fact`):

- the project's memory, in ~/.quark/memory/projects/<folder>-<hash>.md, one per workspace,
  for facts about this project (how to run its tests, decisions taken, what not to touch);
- the user's memory, in ~/.quark/memory/user.md, for preferences that hold in every project
  (language, style, tools they like).

Both live under ~/.quark, never in the workspace, so they don't end up in a commit. The agent
adds and corrects facts with the `remember` tool and deletes them with `forget`; both files go into the system prompt
of every request (see `MemoryStore.prompt_section()`), so a fact saved in one session, or in
another conversation running at the same time, is there on the next request. The user sees
and edits them with /memory, or opens the files themselves.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .secrets import redact_secrets
from .tools.base import Tool

REMEMBER_TOOL = "remember"
FORGET_TOOL = "forget"
MEMORY_TOOLS = frozenset({REMEMBER_TOOL, FORGET_TOOL})
SCOPES = ("project", "user")
# Per file. Both files go into every request, so they have to stay small even for a local
# model with an 8k window: past this, the agent is asked to merge or drop facts first.
MAX_FILE_CHARS = 6000
MAX_FACT_CHARS = 400
_LOCK_STALE_SECONDS = 10.0
_thread_lock = threading.Lock()

PROMPT_GUIDE = (
    "Memory: you keep facts between sessions with the remember and forget tools. Call remember "
    "when the user states a preference, corrects you, or asks you to remember something, and "
    "when you learn something about this project that a later session would otherwise have to "
    "ask or rediscover (how to build or test it, a decision, a convention). One short fact per "
    "call. To correct a saved fact, call remember with the old one in `replaces`; delete a "
    "wrong one with forget. Never save passwords, keys or tokens, the steps of the task in "
    "progress, or what the project's files already say. Scope \"user\" is for the user's own "
    "preferences in every project; \"project\" (the default) is for this project only. "
    "Saved facts can go out of date: when the files say otherwise, trust the files and correct "
    "the memory."
)


def project_key(workspace: Path) -> str:
    """A file name for `workspace`: its folder name, readable, plus a hash of the full path so
    two projects with the same folder name don't share a memory."""
    resolved = str(Path(workspace).expanduser().resolve())
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:10]
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(resolved).name).strip("-.") or "root"
    return f"{name[:40]}-{digest}"


def _clean(text: str) -> str:
    """One line: no newlines, control characters or list markers of its own."""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"^(?:[-*•]\s*)+", "", text).strip()


class MemoryRefused(ValueError):
    """A request the store refuses; the message is for the model or the user."""


class MemoryStore:
    def __init__(self, workspace: Path, root: Path | None = None):
        self.workspace = Path(workspace).expanduser().resolve()
        if root is None:
            from . import config

            root = config.CONFIG_DIR / "memory"
        self.root = Path(root)
        self.project_path = self.root / "projects" / f"{project_key(self.workspace)}.md"
        self.user_path = self.root / "user.md"
        # False with --minimal-tools: the memory is read, but there are no tools to change it.
        self.writable = True

    # -- reading -------------------------------------------------------------------------------

    def path(self, scope: str) -> Path:
        if scope not in SCOPES:
            raise MemoryRefused(f"scope must be 'project' or 'user', not {scope!r}")
        return self.project_path if scope == "project" else self.user_path

    def facts(self, scope: str) -> list[str]:
        path = self.path(scope)
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        facts = []
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith(("- ", "* ")):
                fact = _clean(stripped[2:])
                if fact:
                    facts.append(fact)
            elif stripped and not stripped.startswith("#"):
                # A line the user wrote by hand without a dash still counts.
                facts.append(_clean(stripped))
        return facts

    def prompt_section(self) -> str | None:
        """What goes into the system prompt: the guide plus both memories, or None when the
        store can't be read at all (it then never stops a turn)."""
        project, user = self.facts("project"), self.facts("user")
        parts = [PROMPT_GUIDE] if self.writable else []
        if user:
            parts.append("Memory, user (every project):\n" + "\n".join(f"- {f}" for f in user))
        if project:
            parts.append(
                f"Memory, project ({self.workspace.name}):\n" + "\n".join(f"- {f}" for f in project)
            )
        return "\n\n".join(parts) or None

    # -- writing -------------------------------------------------------------------------------

    @contextmanager
    def _locked(self, path: Path) -> Iterator[None]:
        """One writer at a time: a thread lock for the conversations of one `quark web`, and a
        lock file for separate processes (terminal, Telegram and web on the same project)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = path.with_suffix(path.suffix + ".lock")
        with _thread_lock:
            deadline = time.monotonic() + 5.0
            while True:
                try:
                    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    os.close(fd)
                    break
                except FileExistsError:
                    try:
                        if time.time() - lock.stat().st_mtime > _LOCK_STALE_SECONDS:
                            lock.unlink(missing_ok=True)  # left behind by a process that died
                            continue
                    except OSError:
                        continue
                    if time.monotonic() > deadline:
                        raise MemoryRefused("the memory file is busy; try again") from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                lock.unlink(missing_ok=True)

    def _write(self, scope: str, facts: list[str]) -> None:
        path = self.path(scope)
        title = "Quark memory: user" if scope == "user" else f"Quark memory: {self.workspace}"
        body = f"# {title}\n\n" + "".join(f"- {fact}\n" for fact in facts)
        tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
        tmp.write_text(body, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)

    @staticmethod
    def _checked(text: str) -> str:
        fact = _clean(text)
        if not fact:
            raise MemoryRefused("the fact is empty: pass the fact to save in `fact`")
        if len(fact) > MAX_FACT_CHARS:
            raise MemoryRefused(f"keep each fact under {MAX_FACT_CHARS} characters; split or shorten it")
        if redact_secrets(fact) != fact:
            raise MemoryRefused("that looks like a password, key or token; memory never keeps secrets")
        return fact

    @staticmethod
    def _find(facts: list[str], old: str) -> int:
        old = _clean(old)
        if not old:
            raise MemoryRefused("say which saved fact, or part of it")
        exact = [i for i, fact in enumerate(facts) if fact == old]
        if exact:
            return exact[0]
        matches = [i for i, fact in enumerate(facts) if old.lower() in fact.lower()]
        if not matches:
            raise MemoryRefused(f"no fact in memory contains {old!r}")
        if len(matches) > 1:
            listed = "; ".join(facts[i] for i in matches[:5])
            raise MemoryRefused(f"{len(matches)} facts contain {old!r}, give more of the text: {listed}")
        return matches[0]

    def _fits(self, facts: list[str]) -> None:
        size = sum(len(f) + 3 for f in facts)
        if size > MAX_FILE_CHARS:
            raise MemoryRefused(
                f"memory is full ({size} of {MAX_FILE_CHARS} characters); merge or remove "
                "facts that no longer matter, then try again"
            )

    def add(self, text: str, scope: str = "project") -> str:
        fact = self._checked(text)
        path = self.path(scope)
        with self._locked(path):
            facts = self.facts(scope)
            if any(f.lower() == fact.lower() for f in facts):
                return f"Saved to {scope} memory (it was there already): {fact}"
            facts.append(fact)
            self._fits(facts)
            self._write(scope, facts)
        return f"Saved to {scope} memory: {fact}"

    def update(self, old_text: str, text: str, scope: str = "project") -> str:
        fact = self._checked(text)
        path = self.path(scope)
        with self._locked(path):
            facts = self.facts(scope)
            index = self._find(facts, old_text)
            before = facts[index]
            facts[index] = fact
            self._fits(facts)
            self._write(scope, facts)
        return f"Updated {scope} memory: {before} → {fact}"

    def remove(self, old_text: str, scope: str = "project") -> str:
        path = self.path(scope)
        with self._locked(path):
            facts = self.facts(scope)
            index = self._find(facts, old_text)
            removed = facts.pop(index)
            self._write(scope, facts)
        return f"Removed from {scope} memory: {removed}"

    def remove_at(self, number: int, scope: str) -> str:
        path = self.path(scope)
        with self._locked(path):
            facts = self.facts(scope)
            if not 1 <= number <= len(facts):
                raise MemoryRefused(f"there is no fact {number} in {scope} memory")
            removed = facts.pop(number - 1)
            self._write(scope, facts)
        return f"Removed from {scope} memory: {removed}"

    def move(self, number: int, scope: str) -> str:
        """Moves fact `number` of `scope` to the other memory, e.g. a preference the model saved
        for the project that the user wants in every project."""
        other = "user" if scope == "project" else "project"
        fact = self.facts(scope)[number - 1] if 1 <= number <= len(self.facts(scope)) else None
        if fact is None:
            raise MemoryRefused(f"there is no fact {number} in {scope} memory")
        self.add(fact, other)
        self.remove(fact, scope)
        return f"Moved to {other} memory: {fact}"

    def clear(self, scope: str) -> str:
        path = self.path(scope)
        with self._locked(path):
            path.unlink(missing_ok=True)
        return f"Cleared the {scope} memory."


class RememberTool(Tool):
    name = REMEMBER_TOOL
    description = (
        "Saves one fact to your memory, which lasts between sessions. Call it once per fact, "
        "then carry on: the fact is saved. To correct a saved fact, pass the old one in "
        "`replaces`."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "fact": {"type": "string", "description": "The fact, one short sentence"},
            "scope": {
                "type": "string",
                "enum": list(SCOPES),
                "description": (
                    "user: about the user (language, tone, how they like to work), kept for every "
                    "project. project (default): about this project only"
                ),
            },
            "replaces": {"type": "string", "description": "Optional: part of a saved fact this one replaces"},
        },
        "required": ["fact"],
    }

    def __init__(self, store: MemoryStore):
        self.store = store

    def run(self, fact: str = "", scope: str = "project", replaces: str = "", **_: Any) -> str:
        scope = (scope or "project").strip().lower()
        try:
            if (replaces or "").strip():
                result = self.store.update(replaces, fact, scope)
            else:
                result = self.store.add(fact, scope)
        except MemoryRefused as exc:
            return f"Error: {exc}"
        except OSError as exc:
            return f"Error: couldn't write the memory file: {exc}"
        return result


class ForgetTool(Tool):
    name = FORGET_TOOL
    description = "Deletes a fact from your memory that is wrong or no longer true."
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "fact": {"type": "string", "description": "The saved fact, or a part of it that only it contains"},
            "scope": {"type": "string", "enum": list(SCOPES), "description": "Default: project"},
        },
        "required": ["fact"],
    }

    def __init__(self, store: MemoryStore):
        self.store = store

    def run(self, fact: str = "", scope: str = "project", **_: Any) -> str:
        scope = (scope or "project").strip().lower()
        try:
            return f"{self.store.remove(fact, scope)}. Done."
        except MemoryRefused as exc:
            return f"Error: {exc}"
        except OSError as exc:
            return f"Error: couldn't write the memory file: {exc}"


def resolve_memory(override: bool | None = None) -> bool:
    """On unless --no-memory, QUARK_MEMORY=0 or "memory": false in ~/.quark/config.json."""
    from . import config

    if override is not None:
        return override
    value = os.environ.get("QUARK_MEMORY", "").strip().lower()
    if value:
        return value in config.TRUTHY
    return config.load_saved_config().get("memory", True) is not False


def attach_memory(tools, workspace: Path, minimal: bool = False, root: Path | None = None) -> MemoryStore | None:
    """Registers the remember and forget tools on `tools` and returns the store, or None when memory is off.
    With --minimal-tools the memory is still read into the prompt, but the agent can't change
    it (that mode registers read-only tools only)."""
    if not resolve_memory():
        return None
    store = MemoryStore(workspace, root)
    store.writable = not minimal
    if not minimal:
        tools.register(RememberTool(store))
        tools.register(ForgetTool(store))
    return store


def combined_context(project_loader, store: MemoryStore | None):
    """A context loader for Agent: the project guide (QUARK.md/AGENTS.md) followed by memory."""

    def load() -> str | None:
        guide = project_loader()
        memory = None
        if store is not None:
            try:
                memory = store.prompt_section()
            except OSError:
                memory = None
        parts = [part for part in (guide, memory) if part]
        return "\n\n".join(parts) or None

    return load


# -- /memory, shared by the terminal, the TUI, quark web and Telegram ----------------------------

MEMORY_USAGE = (
    "Usage: /memory · /memory add [--user] TEXT · /memory forget P2 (or U1) · "
    "/memory move P2 (project ↔ user) · /memory clear project|user"
)


def memory_command(agent, argument: str) -> str:
    store: MemoryStore | None = getattr(agent, "memory", None)
    if store is None:
        return "Memory is off (--no-memory, QUARK_MEMORY=0 or \"memory\": false in ~/.quark/config.json)."
    words = argument.split()
    try:
        if not words:
            return _show(store)
        verb = words[0].lower()
        if verb == "add":
            rest = words[1:]
            scope = "project"
            if rest and rest[0] in ("--user", "user"):
                scope, rest = "user", rest[1:]
            return store.add(" ".join(rest), scope)
        if verb in ("forget", "remove", "rm", "move") and len(words) == 2:
            match = re.fullmatch(r"([PU])(\d+)", words[1].upper())
            if not match:
                return MEMORY_USAGE
            scope = "project" if match.group(1) == "P" else "user"
            if verb == "move":
                return store.move(int(match.group(2)), scope)
            return store.remove_at(int(match.group(2)), scope)
        if verb == "clear" and len(words) == 2 and words[1].lower() in SCOPES:
            return store.clear(words[1].lower())
        return MEMORY_USAGE
    except MemoryRefused as exc:
        return f"Error: {exc}"
    except OSError as exc:
        return f"Error: couldn't change the memory file: {exc}"


def _show(store: MemoryStore) -> str:
    """Blank lines between blocks and a dash per fact, so the web and the desktop app (which
    render Markdown) show the same lines as the terminal."""
    blocks = []
    for scope, letter, label in (
        ("project", "P", f"Project memory ({store.workspace.name})"),
        ("user", "U", "User memory (every project)"),
    ):
        facts = store.facts(scope)
        lines = [f"{label}: {store.path(scope)}"]
        lines.extend(f"- {letter}{i}. {fact}" for i, fact in enumerate(facts, 1))
        if not facts:
            lines.append("- (empty)")
        blocks.append("\n".join(lines))
    blocks.append(MEMORY_USAGE)
    return "\n\n".join(blocks)
