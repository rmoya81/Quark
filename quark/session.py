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
        payload = json.dumps({"messages": [m.to_dict() for m in self.messages], "usage": self.usage}, indent=2)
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

    def fork(self, new_name: str, keep: int | None = None, force: bool = False) -> "Session":
        """A new, separately-saved session under `new_name` in the same workspace,
        starting as a copy of this one's first `keep` messages (or all of them if
        `keep` is None) and its current usage totals. Both sessions are independent
        from here on; neither is modified by changes to the other. Raises
        FileExistsError if `new_name` is already a saved session, unless `force`."""
        new_name = validate_name(new_name)
        target = self.directory / f"{new_name}.json"
        if target.is_file() and not force:
            raise FileExistsError(f"session '{new_name}' already exists")
        forked = Session.__new__(type(self))
        forked.name = new_name
        forked.directory = self.directory
        forked.path = target
        forked.messages = [Message.from_dict(m.to_dict()) for m in self.messages[:keep]]
        forked.usage = {key: dict(entry) for key, entry in self.usage.items()}
        forked.save()
        return forked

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
