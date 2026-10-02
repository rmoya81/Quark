from __future__ import annotations

import json
from pathlib import Path

from .message import Message

SESSIONS_DIR = Path.home() / ".quark" / "sessions"


class Session:
    def __init__(self, name: str = "default"):
        self.name = name
        self.path = SESSIONS_DIR / f"{name}.json"
        self.messages: list[Message] = []
        self.load()

    def load(self) -> None:
        if self.path.is_file():
            data = json.loads(self.path.read_text())
            self.messages = [Message.from_dict(m) for m in data.get("messages", [])]

    def save(self) -> None:
        SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        payload = {"messages": [m.to_dict() for m in self.messages]}
        self.path.write_text(json.dumps(payload, indent=2))

    def append(self, message: Message) -> None:
        self.messages.append(message)

    def clear(self) -> None:
        self.messages = []
        if self.path.is_file():
            self.path.unlink()

    @staticmethod
    def list_sessions() -> list[str]:
        if not SESSIONS_DIR.is_dir():
            return []
        return sorted(p.stem for p in SESSIONS_DIR.glob("*.json"))


class MemorySession(Session):
    """A throwaway conversation that is never written to disk."""

    def __init__(self, name: str = "memory"):
        self.name = name
        self.path = SESSIONS_DIR / f"{name}.json"
        self.messages = []

    def save(self) -> None:
        pass

    def clear(self) -> None:
        self.messages = []
