"""Tasks live in one JSON file: {"version": 1, "tasks": [...]}."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .models import Task

VERSION = 1


class StorageError(Exception):
    pass


def task_to_dict(task: Task) -> dict:
    return {
        "id": task.id,
        "title": task.title,
        "done": task.done,
        "tags": list(task.tags),
        "due": task.due.isoformat() if task.due else None,
    }


def task_from_dict(data: dict) -> Task:
    due = data.get("due")
    return Task(
        id=int(data["id"]),
        title=data["title"],
        done=bool(data.get("done", False)),
        tags=list(data.get("tags", [])),
        due=date.fromisoformat(due) if due else None,
    )


def load(path: str | Path) -> list[Task]:
    path = Path(path)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise StorageError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or "tasks" not in data:
        raise StorageError(f"{path} is not a tracker file")
    return [task_from_dict(item) for item in data["tasks"]]


def save(path: str | Path, tasks: list[Task]) -> None:
    path = Path(path)
    payload = {"version": VERSION, "tasks": [task_to_dict(t) for t in tasks]}
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
