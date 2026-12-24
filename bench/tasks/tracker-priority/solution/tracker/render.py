from __future__ import annotations

from .models import Task


def format_task(task: Task) -> str:
    """One line per task, e.g. `[ ] 3 Pay rent (due 2027-01-05) #home`."""
    parts = ["[x]" if task.done else "[ ]"]
    if task.priority == "high":
        parts.append("!")
    parts += [str(task.id), task.title]
    if task.due:
        parts.append(f"(due {task.due.isoformat()})")
    parts.extend(f"#{tag}" for tag in task.tags)
    return " ".join(parts)
