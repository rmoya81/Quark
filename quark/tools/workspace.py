from __future__ import annotations

from pathlib import Path


class WorkspaceError(Exception):
    """Raised when a tool tries to touch a path outside its workspace."""


def resolve_within(workspace: Path, path: str) -> Path:
    """Resolve `path` (relative or absolute) and ensure it stays inside `workspace`.

    Following symlinks: `Path.resolve()` follows them, so a symlink inside the
    workspace that points outside it is caught by the `relative_to` check below.
    """
    candidate = Path(path)
    candidate = candidate if candidate.is_absolute() else workspace / candidate
    resolved = candidate.expanduser().resolve()

    try:
        resolved.relative_to(workspace)
    except ValueError:
        raise WorkspaceError(f"path '{path}' escapes the workspace ({workspace})") from None
    return resolved
