from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

from .message import Message

SESSIONS_DIR = Path.home() / ".quark" / "sessions"

_VALID_NAME = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}$")


def validate_name(name: str) -> str:
    if not _VALID_NAME.match(name):
        raise ValueError(
            f"Invalid session name {name!r}: use up to 64 letters, digits, '.', '_' or '-'"
        )
    return name


def workspace_dir(workspace: Path | None) -> Path:
    """Sessions are kept per workspace, so one project's history never shows up in another."""
    if workspace is None:
        return SESSIONS_DIR
    resolved = Path(workspace).expanduser().resolve()
    slug = re.sub(r"[^A-Za-z0-9._-]", "_", resolved.name)[:40] or "root"
    digest = hashlib.sha256(str(resolved).encode()).hexdigest()[:10]
    return SESSIONS_DIR / f"{slug}-{digest}"


class Session:
    def __init__(self, name: str = "default", workspace: Path | None = None):
        self.name = validate_name(name)
        self.directory = workspace_dir(workspace)
        self.path = self.directory / f"{name}.json"
        self.messages: list[Message] = []
        # Cumulative token usage for this session, keyed "provider/model" (a session can
        # switch models with /model), as {"input": N, "output": N, "requests": N}.
        self.usage: dict[str, dict[str, int]] = {}
        # Where this session came from, if it was created by fork()/clone():
        # {"name": parent session name, "relation": "fork" | "clone", "at": message count
        # at the branch point}. None for a session nobody branched (e.g. "default").
        self.parent: dict | None = None
        self.load()

    def load(self) -> None:
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.messages = [Message.from_dict(m) for m in data.get("messages", [])]
            self.usage = {
                key: {
                    "input": int(entry.get("input", 0)),
                    "output": int(entry.get("output", 0)),
                    "requests": int(entry.get("requests", 0)),
                }
                for key, entry in data.get("usage", {}).items()
            }
            self.parent = data.get("parent")
        except (ValueError, KeyError, TypeError) as exc:
            # A damaged file shouldn't stop Quark from starting; keep it for inspection.
            backup = self.path.with_suffix(".corrupt.json")
            os.replace(self.path, backup)
            self.messages = []
            print(f"Session {self.name!r} couldn't be read ({exc}); moved it to {backup}.", file=sys.stderr)

    def record_usage(self, key: str, input_tokens: int, output_tokens: int) -> None:
        entry = self.usage.setdefault(key, {"input": 0, "output": 0, "requests": 0})
        entry["input"] += input_tokens
        entry["output"] += output_tokens
        entry["requests"] += 1

    def save(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        payload = json.dumps(
            {
                "messages": [m.to_dict() for m in self.messages],
                "usage": self.usage,
                "parent": self.parent,
            },
            indent=2,
        )
        # Atomic and private: sessions can hold file contents and command output.
        fd, temp = tempfile.mkstemp(dir=self.directory, prefix=f".{self.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.chmod(temp, 0o600)
            os.replace(temp, self.path)
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise

    def append(self, message: Message) -> None:
        self.messages.append(message)

    def fork(
        self, new_name: str, keep: int | None = None, force: bool = False, relation: str = "fork"
    ) -> "Session":
        """A new, separately-saved session under `new_name` in the same workspace,
        starting as a copy of this one's first `keep` messages (or all of them if
        `keep` is None) and its current usage totals. Both sessions are independent
        from here on; neither is modified by changes to the other. Records `self` as
        the new session's parent (see `tree()`), tagged with `relation` ("fork" for a
        branch from an earlier point, "clone" for a full copy of the active branch).
        Raises FileExistsError if `new_name` is already a saved session, unless `force`."""
        new_name = validate_name(new_name)
        target = self.directory / f"{new_name}.json"
        if target.is_file() and not force:
            raise FileExistsError(f"session '{new_name}' already exists")
        forked = Session.__new__(type(self))
        forked.name = new_name
        forked.directory = self.directory
        forked.path = target
        kept = self.messages[:keep]
        forked.messages = [Message.from_dict(m.to_dict()) for m in kept]
        forked.usage = {key: dict(entry) for key, entry in self.usage.items()}
        forked.parent = {"name": self.name, "relation": relation, "at": len(kept)}
        forked.save()
        return forked

    def clone(self, new_name: str, force: bool = False) -> "Session":
        """A new, separately-saved session under `new_name` that copies the whole of
        this session's active branch (all its messages). Shorthand for `fork()` with
        `keep=None` and `relation="clone"` — see `fork()`."""
        return self.fork(new_name, keep=None, force=force, relation="clone")

    def clear(self) -> None:
        self.messages = []
        self.usage = {}
        if self.path.is_file():
            self.path.unlink()

    @staticmethod
    def list_sessions(workspace: Path | None = None) -> list[str]:
        directory = workspace_dir(workspace)
        if not directory.is_dir():
            return []
        return sorted(p.stem for p in directory.glob("*.json") if not p.name.endswith(".corrupt.json"))

    @staticmethod
    def tree(directory: Path) -> list[dict]:
        """Every saved session in `directory` (a resolved sessions directory, i.e. a
        `Session.directory` or `workspace_dir(workspace)` — not a project workspace path),
        as flat nodes `{"name", "parent", "relation", "at", "messages", "mtime"}`
        ("parent"/"relation"/"at" are None for a session nobody forked or cloned). Reads
        each file's JSON directly instead of building `Message` objects, since only the
        counts and lineage are needed. A session whose `parent` points at a name that no
        longer exists still appears, simply with no edge drawn to it by `format_tree()`."""
        if not directory.is_dir():
            return []
        nodes = []
        for path in sorted(directory.glob("*.json")):
            if path.name.endswith(".corrupt.json"):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            parent = data.get("parent") or {}
            nodes.append(
                {
                    "name": path.stem,
                    "parent": parent.get("name"),
                    "relation": parent.get("relation"),
                    "at": parent.get("at"),
                    "messages": len(data.get("messages", [])),
                    "mtime": path.stat().st_mtime,
                }
            )
        return nodes


class MemorySession(Session):
    """A throwaway conversation that is never written to disk."""

    def __init__(self, name: str = "memory"):
        self.name = name
        self.directory = SESSIONS_DIR
        self.path = SESSIONS_DIR / f"{name}.json"
        self.messages = []
        self.usage = {}

    def save(self) -> None:
        pass

    def clear(self) -> None:
        self.messages = []
        self.usage = {}
