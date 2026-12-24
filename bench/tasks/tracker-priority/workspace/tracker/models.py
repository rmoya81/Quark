from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass
class Task:
    id: int
    title: str
    done: bool = False
    tags: list[str] = field(default_factory=list)
    due: date | None = None

    def __post_init__(self) -> None:
        if self.id < 1:
            raise ValueError("task ids start at 1")
        self.title = self.title.strip()
        if not self.title:
            raise ValueError("a task needs a title")
        self.tags = sorted({t.strip().lower() for t in self.tags if t.strip()})
