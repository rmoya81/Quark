from __future__ import annotations

from datetime import date

from .models import PRIORITIES, Task


def sort_key(task: Task) -> tuple:
    """Priority (high first), then due date (tasks with no due date last), then id."""
    return (PRIORITIES.index(task.priority), task.due is None, task.due or date.max, task.id)


def select(tasks: list[Task], tag: str | None = None, show_done: bool = False, priority: str | None = None) -> list[Task]:
    chosen = [
        t
        for t in tasks
        if (show_done or not t.done) and (tag is None or tag.lower() in t.tags) and (priority is None or t.priority == priority)
    ]
    return sorted(chosen, key=sort_key)


def next_id(tasks: list[Task]) -> int:
    return max((t.id for t in tasks), default=0) + 1


def find(tasks: list[Task], task_id: int) -> Task | None:
    return next((t for t in tasks if t.id == task_id), None)
