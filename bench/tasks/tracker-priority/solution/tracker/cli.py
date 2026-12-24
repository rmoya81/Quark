"""tracker [--file PATH] add|list|done|tag|prio ...

    tracker add "Pay rent" --due 2027-01-05 --tag home
    tracker list [--tag home] [--all]
    tracker done 3
    tracker tag 3 urgent
"""

from __future__ import annotations

import argparse
import sys
from datetime import date

from . import query, render, storage
from .models import PRIORITIES, Task

DEFAULT_FILE = "tasks.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tracker")
    parser.add_argument("--file", default=DEFAULT_FILE)
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add")
    add.add_argument("title")
    add.add_argument("--due", type=date.fromisoformat)
    add.add_argument("--tag", action="append", default=[])
    add.add_argument("--priority", "-p", choices=PRIORITIES, default="normal")

    show = sub.add_parser("list")
    show.add_argument("--tag")
    show.add_argument("--all", action="store_true", help="include finished tasks")
    show.add_argument("--priority", choices=PRIORITIES)

    done = sub.add_parser("done")
    done.add_argument("id", type=int)

    tag = sub.add_parser("tag")
    tag.add_argument("id", type=int)
    tag.add_argument("tag")

    prio = sub.add_parser("prio")
    prio.add_argument("id", type=int)
    prio.add_argument("level", choices=PRIORITIES)
    return parser


def fail(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        tasks = storage.load(args.file)
    except storage.StorageError as exc:
        return fail(str(exc))

    if args.command == "add":
        try:
            task = Task(id=query.next_id(tasks), title=args.title, tags=args.tag, due=args.due, priority=args.priority)
        except ValueError as exc:
            return fail(str(exc))
        tasks.append(task)
        storage.save(args.file, tasks)
        print(f"added {task.id}")
        return 0

    if args.command == "list":
        for task in query.select(tasks, tag=args.tag, show_done=args.all, priority=args.priority):
            print(render.format_task(task))
        return 0

    task = query.find(tasks, args.id)
    if task is None:
        return fail(f"no task {args.id}")
    if args.command == "done":
        task.done = True
    elif args.command == "prio":
        task.priority = args.level
    else:
        task.tags = sorted(set(task.tags) | {args.tag.strip().lower()})
    storage.save(args.file, tasks)
    print(f"updated {task.id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
