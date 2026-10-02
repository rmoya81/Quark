from __future__ import annotations

from .tools.workspace import ReadRoots

READ_DIR_USAGE = "Usage: /read-dir, /read-dir add PATH, /read-dir remove PATH"


def read_dir_command(roots: ReadRoots, argument: str) -> str:
    """/read-dir: list, add or remove read-only directories for this session."""
    action, _, path = argument.strip().partition(" ")
    path = path.strip()
    try:
        if not action:
            if not len(roots):
                return "No read-only directories. Add one with /read-dir add PATH."
            return "Read-only directories:\n" + "\n".join(f"- {root}" for root in roots)
        if action == "add" and path:
            added = roots.add(path)
            return f"Quark can now read {added} (not edit it), from the next message on, for this session."
        if action == "remove" and path:
            return f"Quark can no longer read {roots.remove(path)}."
    except ValueError as exc:
        return f"Error: {exc}"
    return READ_DIR_USAGE
