from __future__ import annotations

import hashlib
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

MAX_FILES = 64
MAX_TOTAL_CHARS = 2_000_000


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _merge(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


@dataclass
class _Entry:
    digest: str
    intervals: list[tuple[int, int]] = field(default_factory=list)
    runs: list[str] = field(default_factory=list)
    complete: bool = False

    def size(self) -> int:
        return sum(len(run) for run in self.runs)


class FileEvidence:
    """What the model has actually seen of each file, so edits can't be based on
    stale or imagined contents. In memory only: a new process starts empty."""

    def __init__(self, max_files: int = MAX_FILES, max_total_chars: int = MAX_TOTAL_CHARS):
        self.max_files = max_files
        self.max_total_chars = max_total_chars
        self._entries: OrderedDict[Path, _Entry] = OrderedDict()

    def __contains__(self, path: Path) -> bool:
        return path in self._entries

    def __len__(self) -> int:
        return len(self._entries)

    def clear(self) -> None:
        self._entries.clear()

    def forget(self, path: Path) -> None:
        self._entries.pop(path, None)

    def forget_changed(self) -> list[Path]:
        """Forgets the files whose bytes changed (or that went away) since they were read, and
        returns them. Used after a command or an MCP call, which may change any file: a file it
        left alone stays known, so the model needn't read it again before the next edit."""
        changed = []
        for path, entry in list(self._entries.items()):
            try:
                same = digest(path.read_bytes()) == entry.digest
            except OSError:
                same = False
            if not same:
                changed.append(path)
                self.forget(path)
        return changed

    def record_read(self, path: Path, data: bytes, lines: list[str], start: int, end: int) -> None:
        """Records that lines[start:end] of a file whose bytes are `data` were shown."""
        file_digest = digest(data)
        entry = self._entries.get(path)
        if entry is None or entry.digest != file_digest:
            entry = _Entry(digest=file_digest)
        if end > start:
            entry.intervals = _merge([*entry.intervals, (start, end)])
            entry.runs = [
                *entry.runs,
                *("".join(lines[s:e]) for s, e in entry.intervals),
            ]
            unique = list(dict.fromkeys(entry.runs))
            entry.runs = [r for r in unique if not any(r != o and r in o for o in unique)]
        entry.complete = entry.complete or entry.intervals == [(0, len(lines))] or not lines
        self._store(path, entry)

    def record_full(self, path: Path, data: bytes, text: str) -> None:
        """Records a file whose whole content the model knows (it just wrote it)."""
        lines = text.splitlines(keepends=True)
        entry = _Entry(
            digest=digest(data),
            intervals=[(0, len(lines))] if lines else [],
            runs=[text],
            complete=True,
        )
        self._store(path, entry)

    def record_edit(self, path: Path, data: bytes, old_text: str, new_text: str) -> None:
        """Updates evidence after a successful edit so the model can keep editing
        what it has seen without rereading."""
        entry = self._entries.get(path)
        if entry is None:
            return
        if entry.complete:
            self.record_full(path, data, data.decode("utf-8"))
            return
        old_norm = normalize_newlines(old_text)
        new_norm = normalize_newlines(new_text)
        entry.runs = [
            normalize_newlines(run).replace(old_norm, new_norm, 1)
            if old_norm in normalize_newlines(run)
            else run
            for run in entry.runs
        ]
        entry.digest = digest(data)
        entry.intervals = []
        self._store(path, entry)

    def check_visible(self, path: Path, label: str, old_text: str) -> str | None:
        """Returns an error unless `old_text` lies within what was read. Call after check_current."""
        entry = self._entries[path]
        old_norm = normalize_newlines(old_text)
        if not any(old_norm in normalize_newlines(run) for run in entry.runs):
            return (
                f"Error: old_text is not in the part of {label} you have read; "
                "read that part with read_file before editing it"
            )
        return None

    def check_overwrite(self, path: Path, label: str, data: bytes) -> str | None:
        error = self.check_current(path, label, data)
        if error:
            return error
        if not self._entries[path].complete:
            return (
                f"Error: {label} was only partially read; read the rest "
                "with read_file (offset) before overwriting it"
            )
        return None

    def check_current(self, path: Path, label: str, data: bytes) -> str | None:
        """Returns an error unless the file was read and hasn't changed since."""
        entry = self._entries.get(path)
        if entry is None:
            return f"Error: read {label} with read_file before changing it"
        if entry.digest != digest(data):
            self.forget(path)
            return (
                f"Error: {label} changed since it was last read; "
                "read it again with read_file before changing it"
            )
        self._entries.move_to_end(path)
        return None

    def _store(self, path: Path, entry: _Entry) -> None:
        self._entries[path] = entry
        self._entries.move_to_end(path)
        while len(self._entries) > self.max_files:
            self._entries.popitem(last=False)
        while (
            len(self._entries) > 1
            and sum(e.size() for e in self._entries.values()) > self.max_total_chars
        ):
            self._entries.popitem(last=False)
