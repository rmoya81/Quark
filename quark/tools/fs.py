from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
import threading
from pathlib import Path
from typing import Callable

from .approval import approve_all
from .base import Tool
from .evidence import FileEvidence, normalize_newlines
from .workspace import ReadRoots, resolve_readable, resolve_within

MAX_READ_BYTES = 64 * 1024
MAX_READ_LINES = 500
MAX_LIST_ENTRIES = 500
MAX_LIST_LIMIT = 10_000
MAX_LIST_DEPTH = 3
MAX_FILE_BYTES = 10 * 1024 * 1024


EDIT_QUESTION = "Change this file?"
MAX_PREVIEW = 1200


def _preview(text: str) -> str:
    return text if len(text) <= MAX_PREVIEW else text[:MAX_PREVIEW] + f"\n… ({len(text) - MAX_PREVIEW:,} more characters)"


UNSAVED_NOTE = "this is the editor's open buffer, with changes not saved to disk yet"


# A model's own chat-template markup that ended up inside a tool argument: GLM's tool-call
# syntax, DeepSeek's and Qwen/Hermes-style tags, or the end of a reasoning block followed by
# a tool call. It means the model's output broke down mid-argument (a GLM model once wrote
# 41 KB of that into a document), not text anyone wants in a file.
_LEAKED_MARKUP = re.compile(
    r"<tool_call>\s*[\w.-]+\s*<arg_key>"
    r"|<arg_key>[^<]{1,80}</arg_key>\s*<arg_value>"
    r"|<\uff5ctool\u2581calls?\u2581begin\uff5c>|<\|tool_calls?_(?:section_)?begin\|>"
    r"|</think>\s*\S[^\n]*\n?[\s\S]{0,400}?<tool_call>"
)


def _leaked_markup(new: str, old: str = "") -> str | None:
    """The first piece of leaked markup in `new` that `old` (the file as it was) lacks."""
    for match in _LEAKED_MARKUP.finditer(new):
        if match.group(0) not in old:
            return match.group(0)[:60]
    return None


def _leak_error(path: str, found: str) -> str:
    return (
        f"Error: nothing written to {path}: the content contains your own tool-call markup "
        f"({found!r}), so your output broke down while writing it. Write the file again, "
        "shorter or in parts. If that text really belongs in the file, repeat this exact call."
    )


class _FileTool(Tool):
    # With --edit-mode ask, set on the tools that change files: called with what the change is
    # (front ends replace it with their own dialog, as for run_shell), False refuses the change.
    confirm: Callable[[str], bool] = staticmethod(approve_all)

    def _approved(self, detail: str) -> bool:
        return self.ask(detail)

    def permission_subject(self, arguments):
        path = arguments.get("path")
        return str(path) if path is not None else None

    # Set by `quark acp` when the editor can write files (fs/write_text_file): called with the
    # target and its new content, it returns False when the editor refused, and the tool then
    # writes the file itself.
    client_write: Callable[[Path, str], bool] | None = None
    # Set by `quark acp` when the editor can read files (fs/read_text_file): returns the
    # editor's text for a file (its open buffer, unsaved changes included), or None.
    client_read: Callable[[Path], "str | None"] | None = None

    # The last call refused for leaked markup: repeating it exactly writes it anyway.
    _leak_refused: tuple | None = None

    def _leak_check(self, path: str, key: tuple, new: str, old: str = "") -> str | None:
        found = _leaked_markup(new, old)
        if found is None or self._leak_refused == key:
            self._leak_refused = None
            return None
        self._leak_refused = key
        return _leak_error(path, found)

    def __init__(self, workspace: Path, evidence: FileEvidence | None = None):
        self.workspace = workspace
        self.evidence = evidence if evidence is not None else FileEvidence()

    def _current(self, target: Path, data: bytes | None = None) -> tuple[bytes, bool]:
        """The file as the user sees it: the editor's buffer when Quark runs inside an editor
        and the buffer has unsaved changes, else the bytes on disk. The flag says it came from
        the buffer. Reads, edits and the read-before-edit evidence all use the same version,
        so an edit never puts back the disk text over what the user typed in the editor."""
        if data is None:
            data = target.read_bytes()
        if self.client_read is None:
            return data, False
        try:
            text = self.client_read(target)
        except Exception:  # noqa: BLE001 - the disk is always there to fall back on
            text = None
        if text is None:
            return data, False
        disk = data.decode("utf-8", errors="replace")
        if normalize_newlines(text) == normalize_newlines(disk):
            return data, False
        return text.encode("utf-8"), True

    def _write(self, target: Path, content: str) -> None:
        """Writes `content` to `target`: through the editor when Quark runs inside one (so the
        change lands in its open buffer), checked against the disk, else atomically itself."""
        if self.client_write is not None and self.client_write(target, content):
            try:
                if _verify_written(target, content) is not None:
                    return
            except OSError:
                pass
        _atomic_write(target, content)


MAX_DELETE_FILES = 200


GIT_INTERNALS_ERROR = (
    "is inside .git; Quark's file tools don't change git's own files (its config and hooks "
    "run programs outside the sandbox). Use git commands through run_shell instead"
)


def _in_git_internals(workspace: Path, target: Path) -> bool:
    """True when `target` is a `.git` folder or file, or anything inside one (the project's or a
    nested repository's). Git runs what those files name (core.fsmonitor, filter and diff
    drivers, hooks) outside any sandbox at the user's next `git status`, so the agent may only
    change them through run_shell, where the sandbox keeps .git/config and hooks read-only."""
    try:
        parts = target.relative_to(workspace.resolve()).parts
    except ValueError:
        parts = target.parts
    return any(_is_dot_git(part) for part in parts)


# Characters HFS+ ignores in names (git's is_hfs_dotgit list): `.g\u200cit` is `.git` there.
_HFS_IGNORED = dict.fromkeys(
    [*range(0x200C, 0x2010), *range(0x202A, 0x202F), *range(0x206A, 0x2070), 0xFEFF]
)


def _is_dot_git(part: str) -> bool:
    """Whether one path component names `.git` on some file system. Windows ignores case and
    trailing dots and spaces (`.GIT`, `.git.`), `.git:stream` is a stream of it, and `GIT~1` is
    its short 8.3 name; HFS+ on macOS ignores case and some invisible characters."""
    name = part.translate(_HFS_IGNORED).rstrip(". ").lower()
    return name == ".git" or name.startswith(".git:") or re.fullmatch(r"git~\d+(:.*)?", name) is not None


def _unsafe_target(target: Path) -> str | None:
    """Why a file must not be rewritten or deleted, or None when it is a plain, unshared file."""
    info = target.lstat()
    if stat.S_ISLNK(info.st_mode):
        return "is a symbolic link"
    if not stat.S_ISREG(info.st_mode):
        return "is not a regular file"
    if info.st_nlink > 1:
        return "has other hard links, so changing it would also change those paths"
    return None


_UMASK_LOCK = threading.Lock()


def _new_file_mode() -> int | None:
    """The mode open() would give a new file (0o666 less the umask). mkstemp makes its temp
    file 0o600, so without this every file Quark created was readable only by its owner."""
    if os.name == "nt":
        return None
    try:
        with open("/proc/self/status", encoding="ascii") as status:
            for line in status:
                if line.startswith("Umask:"):
                    return 0o666 & ~int(line.split()[1], 8)
    except (OSError, ValueError):
        pass
    with _UMASK_LOCK:  # os.umask can only be read by setting it
        mask = os.umask(0o022)
        os.umask(mask)
    return 0o666 & ~mask


def _atomic_write(target: Path, content: str) -> None:
    """Write via a temp file in the same directory, so a crash never leaves half a file."""
    mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else _new_file_mode()
    fd, temp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(temp_name, mode)
        os.replace(temp_name, target)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _verify_written(target: Path, expected: str) -> bytes | None:
    data = target.read_bytes()
    try:
        actual = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if actual.replace("\r\n", "\n") != expected.replace("\r\n", "\n"):
        return None
    return data


class ReadFileTool(_FileTool):
    def __init__(
        self, workspace: Path, evidence: FileEvidence | None = None, read_roots: ReadRoots | None = None
    ):
        super().__init__(workspace, evidence)
        self.read_roots = read_roots

    name = "read_file"
    description = "Read a file in the workspace. Use offset to continue a truncated read."
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path."},
            "offset": {"type": "integer", "description": "1-based start line."},
            "limit": {"type": "integer", "description": "Maximum lines to return (default and max 500)."},
            "column": {"type": "integer", "description": "1-based character to continue a very long line from."},
        },
        "required": ["path"],
    }

    def run(self, path: str, offset: int = 1, column: int = 1, limit: int | None = None) -> str:
        target = resolve_readable(self.workspace, self.read_roots, path)
        if not target.is_file():
            return f"Error: {path} is not a file"

        before = target.stat()
        if before.st_size > MAX_FILE_BYTES:
            return f"Error: {path} is larger than {MAX_FILE_BYTES // 1024 // 1024} MiB"
        data = target.read_bytes()
        after = target.stat()
        if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns) or len(data) != after.st_size:
            return f"Error: {path} changed while it was being read; read it again"
        data, unsaved = self._current(target, data)
        lines = data.decode("utf-8", errors="replace").splitlines(keepends=True)
        start = max(offset, 1) - 1
        if lines and start >= len(lines):
            return f"Error: offset {offset} is past the end of {path} ({len(lines)} lines)"

        end = start
        size = 0
        max_lines = min(max(limit or MAX_READ_LINES, 1), MAX_READ_LINES)
        while end < len(lines) and end - start < max_lines:
            line_size = len(lines[end].encode("utf-8"))
            if size + line_size > MAX_READ_BYTES:
                break
            size += line_size
            end += 1

        if (end == start and start < len(lines)) or (column > 1 and start < len(lines)):
            # Part of a line longer than the byte cap: shown in pieces, but it isn't evidence.
            line = lines[start].rstrip("\n")
            first = max(column, 1) - 1
            text = line[first:].encode("utf-8")[:MAX_READ_BYTES].decode("utf-8", errors="ignore")
            self.evidence.record_read(target, data, lines, start, start)
            shown_end = first + len(text)
            note = f"[partial line {start + 1}: characters {first + 1}-{shown_end} of {len(line)}"
            if shown_end < len(line):
                note += f"; call read_file with offset={start + 1} column={shown_end + 1} to continue"
            elif start + 1 < len(lines):
                note += f"; call read_file with offset={start + 2} for the next lines"
            return f"{text}\n{note}]"

        self.evidence.record_read(target, data, lines, start, end)
        text = "".join(lines[start:end])
        if start > 0 or end < len(lines):
            text = text.rstrip("\n")
            text += f"\n[truncated: showing lines {start + 1}-{end} of {len(lines)}"
            if end < len(lines):
                text += f"; call read_file with offset={end + 1} to continue"
            text += "]"
        if unsaved:
            text = text.rstrip("\n") + f"\n[{UNSAVED_NOTE}]"
        return text


class WriteFileTool(_FileTool):
    approval_question = EDIT_QUESTION
    name = "write_file"
    description = "Create a file, or overwrite one you fully read. Use edit_file for small changes."
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path."},
            "content": {"type": "string", "description": "New file content."},
        },
        "required": ["path", "content"],
    }

    def run(self, path: str, content: str) -> str:
        target = resolve_within(self.workspace, path)
        if _in_git_internals(self.workspace, target):
            return f"Error: {path} {GIT_INTERNALS_ERROR}"
        if target.exists():
            if not target.is_file():
                return f"Error: {path} is not a file"
            problem = _unsafe_target(target)
            if problem:
                return f"Error: {path} {problem}"
            error = self.evidence.check_overwrite(target, path, self._current(target)[0])
            if error:
                return error

        before = ""
        if target.exists():
            try:
                before = target.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
        leak = self._leak_check(path, ("write", path, hash(content)), content, before)
        if leak:
            return leak
        verb = "overwrite" if target.exists() else "create"
        if not self._approved(f"{verb} {path}:\n{_preview(content)}"):
            return f"Error: the user rejected writing {path}"
        target.parent.mkdir(parents=True, exist_ok=True)
        self._write(target, content)

        data = _verify_written(target, content)
        if data is None:
            self.evidence.forget(target)
            return f"Error: {path} does not contain the requested content after writing; read it again"
        self.evidence.record_full(target, data, content)
        return f"Wrote {len(content)} characters to {path}"


class EditFileTool(_FileTool):
    approval_question = EDIT_QUESTION
    name = "edit_file"
    description = (
        "Replace one or more exact, unique text matches in a file you have read. Pass "
        "old_text/new_text for a single edit, or edits (a list of {old_text, new_text}) to "
        "make several changes to the same file in one call — applied in order, atomically: "
        "if any of them doesn't match, none of them are written."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path."},
            "old_text": {"type": "string", "description": "Exact text to find (must be unique). Omit if using edits."},
            "new_text": {"type": "string", "description": "Replacement text. Omit if using edits."},
            "edits": {
                "type": "array",
                "description": (
                    "Several old_text/new_text edits to apply together, in order, instead of a "
                    "single old_text/new_text pair."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "old_text": {"type": "string", "description": "Exact text to find (must be unique)."},
                        "new_text": {"type": "string", "description": "Replacement text."},
                    },
                    "required": ["old_text", "new_text"],
                },
                "minItems": 1,
            },
        },
        "required": ["path"],
    }

    def run(
        self,
        path: str,
        old_text: str | None = None,
        new_text: str | None = None,
        edits: list[dict] | None = None,
    ) -> str:
        if isinstance(edits, str):
            # Some models (often local ones) send a nested array as a JSON string.
            try:
                edits = json.loads(edits)
            except json.JSONDecodeError:
                return "Error: edits must be a list of {old_text, new_text} objects"
        if edits and old_text is not None and new_text is not None and isinstance(edits, list):
            # Small models often send both: the same change twice, or "this one and also these".
            # Read old_text/new_text as the first change and edits as the ones after it (a repeat
            # of the first is dropped); everything is still checked before anything is written.
            first = {"old_text": old_text, "new_text": new_text}
            edits = [first] + [
                edit
                for edit in edits
                if not (isinstance(edit, dict) and (edit.get("old_text"), edit.get("new_text")) == (old_text, new_text))
            ]
            old_text = new_text = None
        if edits:
            if old_text is not None or new_text is not None:
                return "Error: give either old_text/new_text or edits, not both"
            if not isinstance(edits, list) or not all(
                isinstance(edit, dict) and isinstance(edit.get("old_text"), str) and isinstance(edit.get("new_text"), str)
                for edit in edits
            ):
                return "Error: edits must be a list of {old_text, new_text} objects, both strings"
            pairs = [(edit["old_text"], edit["new_text"]) for edit in edits]
        elif old_text is not None and new_text is not None:
            pairs = [(old_text, new_text)]
        else:
            return "Error: give either old_text/new_text or a non-empty edits list"

        target = resolve_within(self.workspace, path)
        if _in_git_internals(self.workspace, target):
            return f"Error: {path} {GIT_INTERNALS_ERROR}"
        if not target.is_file():
            return f"Error: {path} is not a file"
        problem = _unsafe_target(target)
        if problem:
            return f"Error: {path} {problem}"

        current, unsaved = self._current(target)
        error = self.evidence.check_current(target, path, current)
        if error:
            return error

        text = current.decode("utf-8") if unsaved else target.read_text(encoding="utf-8")
        original = text
        for index, (old, new) in enumerate(pairs, start=1):
            label = path if len(pairs) == 1 else f"{path} (edit {index}/{len(pairs)})"
            occurrences = text.count(old)
            if occurrences == 0:
                return f"Error: old_text not found in {label}"
            if occurrences > 1:
                return f"Error: old_text matches {occurrences} times in {label}; must be unique"
            error = self.evidence.check_visible(target, path, old)
            if error:
                return error
            text = text.replace(old, new, 1)

        leak = self._leak_check(
            path, ("edit", path, hash(tuple(pairs))), "\n".join(new for _, new in pairs), original
        )
        if leak:
            return leak
        change = "\n".join(
            "\n".join(["- " + line for line in old.splitlines()] + ["+ " + line for line in new.splitlines()])
            for old, new in pairs
        )
        if not self._approved(f"edit {path}:\n{_preview(change)}"):
            return f"Error: the user rejected the edit to {path}"
        self._write(target, text)

        data = _verify_written(target, text)
        if data is None:
            self.evidence.forget(target)
            return f"Error: {path} does not contain the requested edit after writing; read it again"
        for old, new in pairs:
            self.evidence.record_edit(target, data, old, new)
        if len(pairs) == 1:
            return f"Edited {path}"
        return f"Edited {path} ({len(pairs)} changes)"


class DeleteFileTool(_FileTool):
    approval_question = EDIT_QUESTION
    name = "delete_file"
    description = "Delete a file in the workspace."
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "File path."}},
        "required": ["path"],
    }

    def run(self, path: str) -> str:
        target = resolve_within(self.workspace, path)
        if _in_git_internals(self.workspace, target):
            return f"Error: {path} {GIT_INTERNALS_ERROR}"
        if not target.is_file():
            return f"Error: {path} is not a file"
        problem = _unsafe_target(target)
        if problem:
            return f"Error: {path} {problem}"
        error = self.evidence.check_current(target, path, target.read_bytes())
        if error:
            return error
        if not self._approved(f"delete {path}"):
            return f"Error: the user rejected deleting {path}"
        target.unlink()
        self.evidence.forget(target)
        return f"Deleted {path}"


class DeleteDirectoryTool(_FileTool):
    approval_question = EDIT_QUESTION
    name = "delete_directory"
    description = (
        "Delete a directory in the workspace: empty ones directly; with recursive=true only "
        "when you have read the current content of every file inside."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Directory path."},
            "recursive": {"type": "boolean", "description": "Also delete the files inside."},
        },
        "required": ["path"],
    }

    def run(self, path: str, recursive: bool = False) -> str:
        target = resolve_within(self.workspace, path)
        if _in_git_internals(self.workspace, target):
            return f"Error: {path} {GIT_INTERNALS_ERROR}"
        if target == self.workspace.resolve():
            return "Error: refusing to delete the workspace root"
        if target.is_symlink() or not target.is_dir():
            return f"Error: {path} is not a directory"

        files: list[Path] = []
        for root, dirs, names in os.walk(target):
            for name in dirs + names:
                entry = Path(root) / name
                if entry.is_symlink() or (not entry.is_dir() and not entry.is_file()):
                    return f"Error: {path} contains a symbolic link or special file ({entry.name}); delete it another way"
            files.extend(Path(root) / name for name in names)
            if len(files) > MAX_DELETE_FILES:
                return f"Error: {path} has more than {MAX_DELETE_FILES} files; delete it in smaller parts"

        if not recursive:
            if any(target.iterdir()):
                return f"Error: {path} is not empty; use recursive=true after reading its files"
            if not self._approved(f"delete the empty directory {path}"):
                return f"Error: the user rejected deleting {path}"
            target.rmdir()
            return f"Deleted directory {path}"

        for file in files:
            problem = _unsafe_target(file)
            if problem:
                return f"Error: {file.relative_to(target)} {problem}"
            error = self.evidence.check_current(file, str(file.relative_to(self.workspace.resolve())), file.read_bytes())
            if error:
                return error
        if not self._approved(f"delete the directory {path} and its {len(files)} file(s)"):
            return f"Error: the user rejected deleting {path}"
        shutil.rmtree(target)
        for file in files:
            self.evidence.forget(file)
        return f"Deleted directory {path} ({len(files)} file(s))"


class ListDirTool(Tool):
    name = "list_dir"
    description = (
        "List a directory's contents. Pass depth 2 or 3 to see subdirectories too in one call "
        "(the project's layout at a glance); dependency, cache and VCS folders are summarized, not listed."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Directory path."},
            "depth": {
                "type": "integer",
                "description": f"Levels to show: 1 (default) is just this directory, at most {MAX_LIST_DEPTH}.",
            },
            "limit": {"type": "integer", "description": f"Maximum entries (default {MAX_LIST_ENTRIES})."},
        },
        "required": [],
    }

    def __init__(self, workspace: Path, read_roots: ReadRoots | None = None):
        self.workspace = workspace
        self.read_roots = read_roots

    def run(self, path: str = ".", limit: int | None = None, depth: int | None = None) -> str:
        target = resolve_readable(self.workspace, self.read_roots, path)
        if not target.is_dir():
            return f"Error: {path} is not a directory"

        limit = min(max(limit or MAX_LIST_ENTRIES, 1), MAX_LIST_LIMIT)
        depth = min(max(depth or 1, 1), MAX_LIST_DEPTH)

        def kind(entry: Path) -> str:
            # Symlinks are shown but never followed.
            if entry.is_symlink():
                return "l"
            return "d" if entry.is_dir() else "f"

        if depth == 1:
            entries = sorted(target.iterdir())
            if not entries:
                return "(empty)"
            lines = [f"{kind(e)} {e.name}" for e in entries[:limit]]
            if len(entries) > limit:
                lines.append(f"... ({len(entries) - limit} more; pass a larger limit to see them)")
            return "\n".join(lines)

        from .search import _is_skipped_dir

        lines: list[str] = []
        hidden = 0

        def walk(directory: Path, level: int) -> None:
            nonlocal hidden
            try:
                entries = sorted(directory.iterdir())
            except OSError:
                return
            for entry in entries:
                if len(lines) >= limit:
                    hidden += 1
                    continue
                indent = "  " * (level - 1)
                entry_kind = kind(entry)
                if entry_kind == "d" and _is_skipped_dir(entry.name):
                    lines.append(f"{indent}d {entry.name}/ (not listed)")
                    continue
                lines.append(f"{indent}{entry_kind} {entry.name}{'/' if entry_kind == 'd' else ''}")
                if entry_kind == "d" and level < depth:
                    walk(entry, level + 1)

        walk(target, 1)
        if not lines:
            return "(empty)"
        if hidden:
            lines.append(f"... ({hidden} more; pass a larger limit or a smaller depth)")
        return "\n".join(lines)
