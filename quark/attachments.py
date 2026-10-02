from __future__ import annotations

import os
import re
from pathlib import Path

from .tools.base import ToolRegistry
from .tools.search import _is_skipped_dir
from .tools.workspace import WorkspaceError, resolve_readable

MAX_ATTACHMENTS = 8
MAX_INDEX_ENTRIES = 10_000

_MENTION = re.compile(r"(?<!\S)@([^\s@]+)")
_TRAILING_PUNCTUATION = ".,;:!?)]}'\""


def expand_attachments(text: str, tools: ToolRegistry) -> str:
    """Appends the contents of files mentioned as @path in `text`. Reading goes through
    read_file, so the usual confinement (workspace and read-only directories) and size limits apply, and an attached
    file counts as read for later edits."""
    read_file = tools.get("read_file")
    if read_file is None:
        return text

    attached: list[str] = []
    blocks: list[str] = []
    for match in _MENTION.finditer(text):
        path = match.group(1).rstrip(_TRAILING_PUNCTUATION)
        if path in attached or len(attached) >= MAX_ATTACHMENTS:
            continue
        try:
            if not resolve_readable(read_file.workspace, read_file.read_roots, path).is_file():
                continue
        except WorkspaceError:
            continue
        attached.append(path)
        blocks.append(f"[Attached file @{path}]\n{read_file.run(path=path)}")

    if not blocks:
        return text
    return text + "\n\n" + "\n\n".join(blocks)


def index_workspace(workspace: Path, limit: int = MAX_INDEX_ENTRIES) -> list[str]:
    """Workspace-relative file paths for @ autocomplete; never sent to the model."""
    paths: list[str] = []
    for root, dirs, files in os.walk(workspace):
        dirs[:] = sorted(d for d in dirs if not _is_skipped_dir(d))
        for name in sorted(files):
            paths.append(Path(root, name).relative_to(workspace).as_posix())
            if len(paths) >= limit:
                return paths
    return paths


def complete_mention(fragment: str, paths: list[str]) -> str | None:
    """Best path for an @fragment: a path starting with it, else a file name starting
    with it, else a path containing it."""
    fragment = fragment.lower()
    for test in (
        lambda p: p.lower().startswith(fragment),
        lambda p: p.rsplit("/", 1)[-1].lower().startswith(fragment),
        lambda p: fragment in p.lower(),
    ):
        for path in paths:
            if test(path):
                return path
    return None
