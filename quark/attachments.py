from __future__ import annotations

import base64
import os
import re
from pathlib import Path

from .documents import split_attached_files
from .tools.base import ToolRegistry
from .tools.search import _is_skipped_dir
from .tools.workspace import WorkspaceError, resolve_readable

MAX_ATTACHMENTS = 8
MAX_INDEX_ENTRIES = 10_000
MAX_IMAGES = 4
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}

_MENTION = re.compile(r"(?<!\S)@([^\s@]+)")
# Image paths written without @ (e.g. dragged into the terminal), optionally quoted.
_IMAGE_PATH = re.compile(r"""(?<![\w@])(['"]?)((?:[A-Za-z]:)?[^\s'"@]*\.(?:png|jpe?g|gif|webp))\1(?!\w)""", re.I)
_TRAILING_PUNCTUATION = ".,;:!?)]}'\""


def expand_attachments(text: str, tools: ToolRegistry) -> str:
    return expand_with_images(text, tools, images_ok=False)[0]


def expand_with_images(text: str, tools: ToolRegistry, images_ok: bool = True) -> tuple[str, list[dict]]:
    """Appends the contents of files mentioned as @path in `text`, and returns the images among
    them (also image paths written without @). Text files go through read_file, so the usual
    confinement (workspace and read-only directories) and size limits apply, and an attached
    file counts as read for later edits. Images may also be absolute paths the user typed."""
    read_file = tools.get("read_file")
    if read_file is None:
        return text, []

    attached: list[str] = []
    blocks: list[str] = []
    images: list[dict] = []
    # Not inside attached files (PDF/text from the app): their `@decorator`s and `logo.png`s
    # are the file's content, not the user asking for more attachments.
    scan = split_attached_files(text)[0]
    candidates = [m.group(1).rstrip(_TRAILING_PUNCTUATION) for m in _MENTION.finditer(scan)]
    candidates += [m.group(2) for m in _IMAGE_PATH.finditer(scan)]
    for path in candidates:
        if path in attached or len(attached) >= MAX_ATTACHMENTS:
            continue
        try:
            resolved = resolve_readable(read_file.workspace, read_file.read_roots, path)
        except WorkspaceError:
            # An image path the user typed is their choice, so it may be outside the workspace;
            # the model itself still can't read outside files.
            resolved = Path(path).expanduser()
            if not (resolved.is_absolute() and resolved.suffix.lower() in IMAGE_TYPES):
                continue
            resolved = resolved.resolve()
        if not resolved.is_file():
            continue
        attached.append(path)
        media_type = IMAGE_TYPES.get(resolved.suffix.lower())
        if media_type:
            if not images_ok:
                blocks.append(f"[Image @{path} not attached: this model doesn't accept images]")
            elif len(images) >= MAX_IMAGES:
                blocks.append(f"[Image @{path} not attached: at most {MAX_IMAGES} per message]")
            elif resolved.stat().st_size > MAX_IMAGE_BYTES:
                blocks.append(f"[Image @{path} not attached: larger than {MAX_IMAGE_BYTES // 1024 // 1024} MB]")
            else:
                images.append({"media_type": media_type, "data": base64.b64encode(resolved.read_bytes()).decode()})
                blocks.append(f"[Attached image @{path}]")
            continue
        if resolved.suffix.lower() == ".pdf":
            from .documents import DocumentError, file_block

            try:
                blocks.append(file_block(path, resolved.read_bytes(), "application/pdf", source_path=resolved))
            except (DocumentError, OSError) as exc:
                blocks.append(f"[PDF @{path} not attached: {exc}]")
            continue
        blocks.append(f"[Attached file @{path}]\n{read_file.run(path=path)}")

    if not blocks:
        return text, images
    return text + "\n\n" + "\n\n".join(blocks), images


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


def _fuzzy_score(fragment: str, path: str) -> float | None:
    """Scores path as a case-insensitive subsequence match of fragment (fragment's
    characters must appear, in order, somewhere in path). None if it doesn't match.
    Higher is better: rewards a longer contiguous run of matched characters, a match
    that starts inside the file name rather than its directory, an earlier start, and
    a shorter overall path."""
    hay = path.lower()
    name_start = len(path) - len(path.rsplit("/", 1)[-1])
    search_from = 0
    first_pos = None
    prev_pos = None
    run = 0
    longest_run = 0
    for ch in fragment.lower():
        pos = hay.find(ch, search_from)
        if pos == -1:
            return None
        if first_pos is None:
            first_pos = pos
        run = run + 1 if prev_pos is not None and pos == prev_pos + 1 else 1
        longest_run = max(longest_run, run)
        prev_pos = pos
        search_from = pos + 1
    score = longest_run * 10 - (first_pos or 0) * 0.5 - len(path) * 0.01
    if first_pos is not None and first_pos >= name_start:
        score += 50
    return score


def rank_mentions(fragment: str, paths: list[str], limit: int = 8) -> list[str]:
    """Ranks paths by fuzzy match against fragment (see `_fuzzy_score`), best first,
    capped at `limit`. An empty fragment matches nothing."""
    if not fragment:
        return []
    scored = ((_fuzzy_score(fragment, path), path) for path in paths)
    ranked = sorted((item for item in scored if item[0] is not None), key=lambda item: (-item[0], item[1]))
    return [path for _, path in ranked[:limit]]


def complete_mention(fragment: str, paths: list[str]) -> str | None:
    """Best path for an @fragment, by fuzzy subsequence match (see `rank_mentions`)."""
    matches = rank_mentions(fragment, paths, limit=1)
    return matches[0] if matches else None
