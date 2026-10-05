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


class ReadRoots:
    """Extra directories the read-only tools may use besides the workspace. Shared by
    those tools and changeable at runtime (e.g. /read-dir); never writable."""

    def __init__(self, paths: list[Path] | None = None):
        self._roots: list[Path] = []
        for path in paths or []:
            self.add(path)

    def __iter__(self):
        return iter(list(self._roots))

    def __len__(self) -> int:
        return len(self._roots)

    def add(self, path: str | Path) -> Path:
        resolved = Path(path).expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"'{path}' is not a directory")
        if resolved not in self._roots:
            self._roots.append(resolved)
        return resolved

    def remove(self, path: str | Path) -> Path:
        resolved = Path(path).expanduser().resolve()
        if resolved not in self._roots:
            raise ValueError(f"'{path}' is not a read-only directory")
        self._roots.remove(resolved)
        return resolved


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def resolve_readable(workspace: Path, roots: ReadRoots | None, path: str) -> Path:
    """Like resolve_within, but also accepts paths inside the read-only directories.
    Relative paths are always relative to the workspace."""
    candidate = Path(path).expanduser()
    candidate = candidate if candidate.is_absolute() else workspace / candidate
    resolved = candidate.resolve()
    if _is_within(resolved, workspace) or any(_is_within(resolved, root) for root in roots or []):
        return resolved
    raise WorkspaceError(
        f"path '{path}' escapes the workspace ({workspace}) and isn't in a read-only directory"
    )
