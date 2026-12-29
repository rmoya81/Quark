from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from .message import Message, said_by_user, without_summary

SESSIONS_DIR = Path.home() / ".quark" / "sessions"

_VALID_NAME = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}\Z")


def validate_name(name: str) -> str:
    # ".corrupt.json" files are the ones set aside by load(), so a name ending so would vanish.
    if not _VALID_NAME.match(name) or name.endswith(".corrupt"):
        raise ValueError(
            f"Invalid session name {name!r}: use up to 64 letters, digits, '.', '_' or '-'"
        )
    return name


TITLE_LENGTH = 60
# A greeting says nothing about the conversation: "Hola" is a poor title, and "Hola, mira el
# login" is "Mira el login". English, Spanish and Catalan.
GREETING = re.compile(
    r"^[¡!¿\s]*(hola|hello|hi|hey|buenas( tardes| noches)?|buenos días|buen día|bon dia|bona tarda|bona nit|bones|"
    r"good (morning|afternoon|evening))\b[\s!.,;:¡]*(quark\b[\s!.,;:]*)?",
    re.IGNORECASE,
)


def first_words(messages, limit: int = TITLE_LENGTH) -> str | None:
    """The start of the first user message of a saved session (`messages` as stored in its JSON),
    on one line, or None. Attached files count by name only."""
    if not isinstance(messages, list):
        return None
    greeting = None
    for message in messages:
        if not isinstance(message, dict) or not said_by_user(message):
            continue
        content = message.get("content")
        if not isinstance(content, str):
            continue
        # After a compaction the first message kept starts with the summary of the earlier ones.
        text = re.sub(r"<attached_file[^>]*>.*?</attached_file>", " ", without_summary(content), flags=re.S)
        text = re.sub(
            r"<command_output[^>]*>.*?</command_output>\s*(\(I ran that command myself; its output is above\.\))?",
            " ",
            text,
            flags=re.S,
        )
        text = " ".join(text.split())
        said = GREETING.sub("", text, count=1).strip()
        if not said:
            greeting = greeting or text  # only if nothing better comes after it
            continue
        if said != text:  # "hola, mira el login" -> "Mira el login"
            said = re.sub(r"^\W*\w", lambda m: m.group(0).upper(), said, count=1)
        return said if len(said) <= limit else said[: limit - 1].rstrip() + "…"
    return greeting


_ACCENTS = re.compile("[\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe20-\ufe2f]")
_ATTACHED_TAG = re.compile(r'<attached_file name="([^"]*)"[^>]*>|</attached_file>')
# Characters shown around a search match. Little before it: the sidebar shows two narrow lines,
# and with wide characters a longer lead would push the match out of sight.
SNIPPET_BEFORE, SNIPPET_AFTER = 12, 80


SEARCH_MAX_BYTES = 32 * 1024 * 1024  # larger sessions are searched by name only


def _fold(text: str) -> str:
    """`text` as search compares it: without case or accents."""
    if text.isascii():
        return text.lower()
    return _ACCENTS.sub("", unicodedata.normalize("NFKD", text)).casefold()


def _snippet(text: str, query: str) -> str | None:
    """The part of `text` around the first match of the (already folded) `query`, or None."""
    folded = _fold(text)
    found = folded.find(query)
    if found < 0:
        return None

    def original(position: int) -> int:
        # Folding can change lengths ("\u00df" -> "ss"), so look for the character that lands there.
        if text.isascii():
            return position
        low, high = 0, len(text)
        while low < high:
            middle = (low + high) // 2
            if len(_fold(text[: middle + 1])) > position:
                high = middle
            else:
                low = middle + 1
        return low

    start = max(0, original(found) - SNIPPET_BEFORE)
    end = original(found + len(query) - 1) + 1 + SNIPPET_AFTER
    cut = ("\u2026" if start else "") + text[start:end] + ("\u2026" if end < len(text) else "")
    return cut.encode("utf-8", "replace").decode("utf-8")  # a lone surrogate can't be sent


_LOCK_FILE = ".lock"
_held: dict[str, tuple[threading.RLock, list]] = {}  # directory -> (lock, [depth, open file])
_held_guard = threading.Lock()


@contextmanager
def _directory_lock(directory: Path):
    """Holds the sessions directory for this process alone: every Quark (web tabs, TUI, Telegram)
    reads and writes the same files, and a rename is a check followed by a move. Reentrant within
    a thread. Where the file system can't lock, it goes on without (as before)."""
    if not directory.is_dir():
        yield
        return
    key = str(directory)
    with _held_guard:
        lock, state = _held.setdefault(key, (threading.RLock(), [0, None]))
    with lock:
        if state[0] == 0:
            state[1] = _lock_file(directory / _LOCK_FILE)
        state[0] += 1
        try:
            yield
        finally:
            state[0] -= 1
            if state[0] == 0 and state[1] is not None:
                _unlock_file(state[1])
                state[1] = None


def _lock_file(path: Path):
    try:
        handle = open(path, "a+b")  # noqa: SIM115 - held open while locked
    except OSError:
        return None
    try:
        if sys.platform == "win32":
            import msvcrt

            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.02)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except (OSError, ImportError):
        handle.close()
        return None
    return handle


def _try_lock(path: Path):
    """An exclusive lock on `path` if nobody holds it: the open file, False when another holder
    has it (in this process or another), or None where the file system can't lock at all."""
    try:
        handle = open(path, "a+b")  # noqa: SIM115 - held open while locked
    except OSError:
        return None
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except ImportError:
        handle.close()
        return None
    except OSError as exc:
        handle.close()
        import errno

        if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK, errno.EDEADLK):
            return False
        return None
    return handle


def _unlock_file(handle) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except (OSError, ImportError):
        pass
    finally:
        handle.close()


def _write_atomic(path: Path, text: str) -> None:
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def workspace_dir(workspace: Path | None) -> Path:
    """Sessions are kept per workspace, so one project's history never shows up in another."""
    if workspace is None:
        return SESSIONS_DIR
    resolved = Path(workspace).expanduser().resolve()
    slug = re.sub(r"[^A-Za-z0-9._-]", "_", resolved.name)[:40] or "root"
    digest = hashlib.sha256(str(resolved).encode()).hexdigest()[:10]
    return SESSIONS_DIR / f"{slug}-{digest}"


class Session:
    _on_disk = False  # whether this object has read or written its file
    _deleted = False  # its file was deleted elsewhere mid-turn: nothing more is saved until load()
    # The file as this object last read or wrote it: its (mtime, size) and what it held, so a
    # save can tell that another Quark wrote in between and keep that instead of overwriting it.
    _synced_stat: tuple[int, int] | None = None
    _synced_messages: list[dict] | None = None
    _synced_usage: dict | None = None

    def __init__(self, name: str = "default", workspace: Path | None = None):
        self.name = validate_name(name)
        self.directory = workspace_dir(workspace)
        self.path = self.directory / f"{name}.json"
        self.messages: list[Message] = []
        # Cumulative token usage for this session, keyed "provider/model" (a session can
        # switch models with /model), as {"input": N, "output": N, "requests": N}, plus
        # "cache_read": N once the server has reported prompt-cache hits (part of "input").
        self.usage: dict[str, dict[str, int]] = {}
        # Where this session came from, if it was created by fork()/clone():
        # {"name": parent session name, "relation": "fork" | "clone", "at": message count
        # at the branch point}. None for a session nobody branched (e.g. "default").
        self.parent: dict | None = None
        self.load()

    def load(self) -> None:
        with _directory_lock(self.directory):
            self._load()

    def _load(self) -> None:
        if self._deleted:  # what the rest of that turn added goes too: a new conversation starts
            self.messages, self.usage, self.parent = [], {}, None
            self._deleted = False
        if not self.path.is_file():
            # Renamed by another front end (see rename())? Follow it, so this one doesn't
            # bring the old name back on its next save.
            new_name = self._renamed_to()
            if new_name is None:
                if self._on_disk:
                    # Deleted by another front end: start empty, so the next save doesn't bring
                    # the deleted conversation back.
                    self.messages, self.usage, self.parent = [], {}, None
                    self._on_disk = False
                return
            self.name = new_name
            self.path = self.directory / f"{new_name}.json"
            if not self.path.is_file():
                return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.messages = [Message.from_dict(m) for m in data.get("messages", [])]
            self.usage = {
                key: {
                    "input": int(entry.get("input", 0)),
                    "output": int(entry.get("output", 0)),
                    "requests": int(entry.get("requests", 0)),
                    **({"cache_read": int(entry["cache_read"])} if entry.get("cache_read") else {}),
                }
                for key, entry in data.get("usage", {}).items()
            }
            self.parent = data.get("parent")
            self._on_disk = True
            self._remember_synced(data.get("messages", []))
        except (ValueError, KeyError, TypeError) as exc:
            # A damaged file shouldn't stop Quark from starting; keep it for inspection.
            backup = self.path.with_suffix(".corrupt.json")
            os.replace(self.path, backup)
            self.messages = []
            print(f"Session {self.name!r} couldn't be read ({exc}); moved it to {backup}.", file=sys.stderr)

    def record_usage(self, key: str, input_tokens: int, output_tokens: int, cache_read: int = 0) -> None:
        entry = self.usage.setdefault(key, {"input": 0, "output": 0, "requests": 0})
        entry["input"] += input_tokens
        entry["output"] += output_tokens
        entry["requests"] += 1
        if cache_read:
            entry["cache_read"] = entry.get("cache_read", 0) + cache_read

    def save(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with _directory_lock(self.directory):
            if self._deleted:
                return
            if self._on_disk and not self.path.is_file():
                # Its file went away since this object read or wrote it (say, mid-turn): another
                # front end renamed it, so write there, or deleted it, so don't bring it back.
                new_name = self._renamed_to()
                if new_name is None or not (self.directory / f"{new_name}.json").is_file():
                    self.messages, self.usage, self.parent = [], {}, None
                    self._on_disk, self._deleted = False, True
                    return
                self.name, self.path = new_name, self.directory / f"{new_name}.json"
            self._merge_others()
            self._write()

    @contextmanager
    def turn(self, waiting: Callable[[], None] | None = None, cancel: threading.Event | None = None):
        """Held for the whole of a turn, by every Quark process (TUI, web, Telegram, chat):
        a second turn on the same session waits for the first to end instead of running at the
        same time and overwriting its messages. `waiting` is called once if it has to wait.
        Yields False if `cancel` was set while waiting (the turn must not run), else True."""
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle = _try_lock(self.directory / f".{self.name}.turn")
        told = False
        while handle is False:
            if cancel is not None and cancel.is_set():
                yield False
                return
            if not told and waiting is not None:
                told = True
                waiting()
            time.sleep(0.2)
            handle = _try_lock(self.directory / f".{self.name}.turn")
        try:
            yield True
        finally:
            if handle is not None:
                _unlock_file(handle)

    def _file_stat(self) -> tuple[int, int] | None:
        try:
            info = self.path.stat()
        except OSError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def _remember_synced(self, messages: list[dict]) -> None:
        self._synced_stat = self._file_stat()
        self._synced_messages = messages
        self._synced_usage = {key: dict(entry) for key, entry in self.usage.items()}

    def _merge_others(self) -> None:
        """Another Quark (the TUI, the web, Telegram) wrote this session since this object read
        or wrote it: keeps what it added instead of overwriting it. When both only added messages,
        theirs go first and this object's new ones after them (its in-memory history follows, so
        the rest of a turn sees them too). When either rewrote earlier messages (compaction, a
        rewind), this object's version is written and the other one is kept next to it, hidden,
        as `.NAME.conflict-TIME.json`."""
        if not self._on_disk or self._synced_messages is None or not self.path.is_file():
            return
        if self._file_stat() == self._synced_stat:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            theirs = data.get("messages", [])
            if not isinstance(theirs, list):
                return
        except (OSError, ValueError):
            return
        base = self._synced_messages
        mine = [m.to_dict() for m in self.messages]
        if theirs == base or theirs == mine:
            return
        if mine[: len(base)] == base and theirs[: len(base)] == base:
            added = mine[len(base) :]
            self.messages = [Message.from_dict(m) for m in theirs + added]
            usage = {key: dict(entry) for key, entry in (data.get("usage") or {}).items() if isinstance(entry, dict)}
            before = self._synced_usage or {}
            for key, entry in self.usage.items():
                old = before.get(key, {})
                into = usage.setdefault(key, {"input": 0, "output": 0, "requests": 0})
                for field in ("input", "output", "requests", "cache_read"):
                    added_count = max(0, int(entry.get(field, 0)) - int(old.get(field, 0)))
                    if field in into or added_count:
                        into[field] = int(into.get(field, 0)) + added_count
            self.usage = usage
            return
        backup = self.directory / f".{self.name}.conflict-{time.strftime('%Y%m%d-%H%M%S')}.json"
        try:
            _write_atomic(backup, json.dumps(data, indent=2))
        except OSError:
            pass

    def _write(self) -> None:
        payload = json.dumps(
            {
                "messages": [m.to_dict() for m in self.messages],
                "usage": self.usage,
                "parent": self.parent,
            },
            indent=2,
        )
        # Atomic and private: sessions can hold file contents and command output.
        fd, temp = tempfile.mkstemp(dir=self.directory, prefix=f".{self.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.chmod(temp, 0o600)
            os.replace(temp, self.path)
            self._on_disk = True
            self._remember_synced(json.loads(payload)["messages"])
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise

    def append(self, message: Message) -> None:
        if message.at is None:
            message.at = round(time.time(), 3)  # for the day lines and times on screen
        self.messages.append(message)

    def fork(
        self, new_name: str, keep: int | None = None, force: bool = False, relation: str = "fork"
    ) -> "Session":
        """A new, separately-saved session under `new_name` in the same workspace,
        starting as a copy of this one's first `keep` messages (or all of them if
        `keep` is None) and its current usage totals. Both sessions are independent
        from here on; neither is modified by changes to the other. Records `self` as
        the new session's parent (see `tree()`), tagged with `relation` ("fork" for a
        branch from an earlier point, "clone" for a full copy of the active branch).
        Raises FileExistsError if `new_name` is already a saved session, unless `force`."""
        new_name = validate_name(new_name)
        target = self.directory / f"{new_name}.json"
        if target.is_file() and not force:
            raise FileExistsError(f"session '{new_name}' already exists")
        forked = Session.__new__(type(self))
        forked.name = new_name
        forked.directory = self.directory
        forked.path = target
        kept = self.messages[:keep]
        forked.messages = [Message.from_dict(m.to_dict()) for m in kept]
        forked.usage = {key: dict(entry) for key, entry in self.usage.items()}
        forked.parent = {"name": self.name, "relation": relation, "at": len(kept)}
        forked.save()
        return forked

    def clone(self, new_name: str, force: bool = False) -> "Session":
        """A new, separately-saved session under `new_name` that copies the whole of
        this session's active branch (all its messages). Shorthand for `fork()` with
        `keep=None` and `relation="clone"` — see `fork()`."""
        return self.fork(new_name, keep=None, force=force, relation="clone")

    def rewind(self, back: int) -> "Session | None":
        """Drops this session's last `back` messages so you can continue down a
        different path from that earlier point, in this same session (unlike `fork`,
        which switches to a new one). The dropped tail isn't lost: it's saved as a new
        session (named '<name>-abandoned', '<name>-abandoned-2', ... — see `tree()`,
        which shows it with relation "abandoned") before truncating, so `/tree` keeps
        it visible and `session.goto()` on it would recover it (not implemented — load
        it under its own name instead). Returns the abandoned Session, or None if
        `back` is 0 or self had no messages beyond the rewind point. Raises ValueError
        if `back` is negative or more than this session has. Call `save()` afterward
        to persist the rewind; the abandoned session is saved immediately."""
        if back < 0 or back > len(self.messages):
            raise ValueError(f"can't rewind {back} message(s): this session has {len(self.messages)}")
        if back == 0:
            return None
        cut = len(self.messages) - back
        abandoned = Session.__new__(type(self))
        abandoned.name = self._next_abandoned_name()
        abandoned.directory = self.directory
        abandoned.path = self.directory / f"{abandoned.name}.json"
        abandoned.messages = [Message.from_dict(m.to_dict()) for m in self.messages]
        abandoned.usage = {key: dict(entry) for key, entry in self.usage.items()}
        abandoned.parent = {"name": self.name, "relation": "abandoned", "at": cut, "summary": None}
        abandoned.save()
        self.messages = self.messages[:cut]
        return abandoned

    @staticmethod
    def unused_name(directory: Path, prefix: str = "chat") -> str:
        """A name for a new conversation that no saved session in `directory` uses yet:
        `chat-20261222-1930`, then `-2`, `-3`... (/new without a name)."""
        base = f"{prefix}-{time.strftime('%Y%m%d-%H%M')}"
        taken = lambda name: (directory / f"{name}.json").is_file()  # noqa: E731
        if not taken(base):
            return base
        n = 2
        while taken(f"{base}-{n}"):
            n += 1
        return f"{base}-{n}"

    def _next_abandoned_name(self) -> str:
        base = f"{self.name}-abandoned"
        if not (self.directory / f"{base}.json").is_file():
            return base
        n = 2
        while (self.directory / f"{base}-{n}.json").is_file():
            n += 1
        return f"{base}-{n}"

    def set_abandoned_summary(self, summary: str) -> None:
        """Attaches a summary of why/what was abandoned to `self.parent` (only
        meaningful on a session `rewind()` created) and saves it. Called separately
        from `rewind()` because producing the summary needs a live model call, which
        `Session` itself has no access to — see `compact.summarize_abandoned_branch()`
        and its callers in tui.py/cli.py."""
        if self.parent is not None:
            self.parent["summary"] = summary
            self.save()

    # Files that belong to one conversation and live beside it as `.NAME<suffix>`: Momentum's
    # goal. They follow a rename and go with a delete or /clear, or a new conversation under
    # the old name would inherit them.
    COMPANIONS = (".goal.json",)

    def _move_companions(self, old_name: str, new_name: str) -> None:
        for suffix in self.COMPANIONS:
            source = self.directory / f".{old_name}{suffix}"
            if source.is_file():
                try:
                    os.replace(source, self.directory / f".{new_name}{suffix}")
                except OSError:
                    pass

    @classmethod
    def remove_companions(cls, directory: Path, name: str) -> None:
        for suffix in cls.COMPANIONS:
            try:
                (Path(directory) / f".{name}{suffix}").unlink()
            except OSError:
                pass

    def clear(self) -> None:
        self.messages = []
        self.usage = {}
        self.remove_companions(self.directory, self.name)
        if self.path.is_file():
            self.path.unlink()
        self._on_disk = self._deleted = False
        # What gets written next is a new conversation: it mustn't be born folded away.
        if self.marks(self.directory).get(self.name) == "archived":
            self.set_mark(self.directory, self.name, None)

    RENAMES_FILE = ".renames.json"

    RENAME_FOLLOW_SECONDS = 86400  # after a day, an old name is free again

    def _renames(self) -> dict[str, dict]:
        """Recent renames in this directory: old name -> {"to": new name, "at": epoch seconds}."""
        try:
            data = json.loads((self.directory / self.RENAMES_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        now = time.time()
        return {
            str(k): v
            for k, v in data.items()
            if isinstance(v, dict) and isinstance(v.get("to"), str) and now - float(v.get("at", 0)) < self.RENAME_FOLLOW_SECONDS
        }

    def _renamed_to(self) -> str | None:
        """The session's current name if it was renamed (following chains), or None."""
        renames = self._renames()
        name, seen = self.name, set()
        while name in renames and name not in seen:
            seen.add(name)
            name = renames[name]["to"]
        return name if name != self.name else None

    def rename(self, new_name: str) -> None:
        """Gives this session a new name: its file moves, sessions forked from it keep pointing
        at it, and other Quark instances that have it open follow the new name (on their next
        save or turn). Raises ValueError for a bad name, FileExistsError if it's taken, and
        FileNotFoundError if another front end renamed or deleted it since this one read it."""
        new_name = validate_name(new_name)
        if new_name == self.name:
            return
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Under the directory lock, so two Quarks can't both find the name free and move onto it.
        with _directory_lock(self.directory):
            if self._deleted or (self._on_disk and not self.path.is_file()):
                raise FileNotFoundError(f"session '{self.name}' was renamed or deleted elsewhere")
            target = self.directory / f"{new_name}.json"
            if target.is_file():
                raise FileExistsError(f"session '{new_name}' already exists")
            old_name = self.name
            # The redirect first, then the move: whoever looks for the old name in between
            # (a Quark without this lock, say) is sent to the new one instead of starting afresh.
            before = self._renames()
            renames = {k: v for k, v in before.items() if k != new_name}
            renames[old_name] = {"to": new_name, "at": time.time()}
            _write_atomic(self.directory / self.RENAMES_FILE, json.dumps(renames, indent=2))
            try:
                if self.path.is_file():
                    os.replace(self.path, target)
                    self.name, self.path, self._on_disk = new_name, target, True
                    self._move_companions(old_name, new_name)
                else:  # never saved: the new name is created now, so it shows up in the list
                    self.name, self.path = new_name, target
                    self._write()
            except BaseException:
                self.name, self.path = old_name, self.directory / f"{old_name}.json"
                _write_atomic(self.directory / self.RENAMES_FILE, json.dumps(before, indent=2))
                raise
            for path in self.directory.glob("*.json"):
                if path.name.startswith("."):
                    continue
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                parent = data.get("parent") if isinstance(data, dict) else None
                if isinstance(parent, dict) and parent.get("name") == old_name:
                    parent["name"] = new_name
                    _write_atomic(path, json.dumps(data, indent=2))
            self.set_mark(self.directory, new_name, self.marks(self.directory).get(old_name))
            self.set_mark(self.directory, old_name, None)

    MARKS_FILE = ".marks.json"

    MARKS = ("pinned", "archived")

    @classmethod
    def marks(cls, directory: Path) -> dict[str, str]:
        """The sessions of `directory` that are pinned or archived: name -> "pinned" | "archived".
        Kept apart from the session files, so marking one never touches its conversation."""
        try:
            data = json.loads((directory / cls.MARKS_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in data.items() if v in cls.MARKS} if isinstance(data, dict) else {}

    @classmethod
    def set_mark(cls, directory: Path, name: str, mark: str | None) -> None:
        """Pins or archives a session (one or the other), or neither with None."""
        if mark is not None and mark not in cls.MARKS:
            raise ValueError(f"Unknown mark {mark!r}: use one of {', '.join(cls.MARKS)}")
        with _directory_lock(directory):  # read, change, write: one Quark at a time
            marks = cls.marks(directory)
            if marks.get(name) == mark:
                return
            marks.pop(name, None)
            if mark:
                marks[name] = mark
            _write_atomic(directory / cls.MARKS_FILE, json.dumps(marks, indent=2))

    @staticmethod
    def list_sessions(workspace: Path | None = None) -> list[str]:
        directory = workspace_dir(workspace)
        if not directory.is_dir():
            return []
        return sorted(
            p.stem for p in directory.glob("*.json") if not p.name.endswith(".corrupt.json") and not p.name.startswith(".")
        )

    @staticmethod
    def tree(directory: Path) -> list[dict]:
        """Every saved session in `directory` (a resolved sessions directory, i.e. a
        `Session.directory` or `workspace_dir(workspace)` — not a project workspace path),
        as flat nodes `{"name", "title", "parent", "relation", "at", "summary", "messages", "mtime", "mark"}`
        ("title" is the start of the first message, for front ends to show next to a name nobody chose)
        ("mark" is "pinned", "archived" or None; "parent"/"relation"/"at"/"summary" are None for a session nobody forked, cloned
        or rewound). Reads each file's JSON directly instead of building `Message`
        objects, since only the counts and lineage are needed. A session whose `parent`
        points at a name that no longer exists still appears, simply with no edge drawn
        to it by `format_tree()`."""
        if not directory.is_dir():
            return []
        nodes = []
        marks = Session.marks(directory)
        for path in sorted(directory.glob("*.json")):
            if path.name.endswith(".corrupt.json") or path.name.startswith("."):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            if not isinstance(data, dict):
                continue
            parent = data.get("parent")
            if not isinstance(parent, dict):
                parent = {}
            messages = data.get("messages")
            nodes.append(
                {
                    "name": path.stem,
                    "title": first_words(messages),
                    "parent": parent.get("name"),
                    "relation": parent.get("relation"),
                    "at": parent.get("at"),
                    "summary": parent.get("summary"),
                    "messages": len(messages) if isinstance(messages, list) else 0,
                    "mtime": path.stat().st_mtime,
                    "mark": marks.get(path.stem),
                }
            )
        return nodes

    @staticmethod
    def search(directory: Path, query: str, stale: Callable[[], bool] = lambda: False) -> list[dict] | None:
        """The sessions in `directory` whose name, or the text of a user or assistant message,
        contains `query`, ignoring case and accents: `{"name", "mtime", "mark", "snippet"}`, name
        matches first, then newest first ("snippet" is None if only the name matched). Only
        reads: a damaged or unexpected file is skipped, not moved aside as `load()` would.
        Gives up and returns None as soon as `stale()` says nobody wants the answer anymore."""
        # strip(): a lone spacing accent ("\u00b4") folds to just a space, which is everywhere.
        query = _fold(" ".join(query.split())).strip()
        if not query or not directory.is_dir():
            return []
        marks = Session.marks(directory)
        results = []
        for path in directory.glob("*.json"):
            if stale():
                return None
            if path.name.endswith(".corrupt.json") or path.name.startswith(".") or not path.is_file():
                continue
            try:
                info = path.stat()
                mtime = info.st_mtime
                snippet = None
                # A huge session would take tens of seconds and gigabytes to parse (and a
                # search nobody waits for would keep running): match only its name.
                messages = [] if info.st_size > SEARCH_MAX_BYTES else json.loads(path.read_text(encoding="utf-8"))["messages"]
                for message in messages:
                    if stale():
                        return None
                    if message["role"] not in ("user", "assistant"):
                        continue
                    text = _ATTACHED_TAG.sub(r"\1", message.get("content") or "")
                    snippet = _snippet(" ".join(text.split()), query)
                    if snippet:
                        break
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                continue
            named = query in _fold(path.stem)
            if named or snippet:
                results.append((not named, -mtime, {"name": path.stem, "mtime": mtime, "mark": marks.get(path.stem), "snippet": snippet}))
        return [result for *_, result in sorted(results, key=lambda r: r[:2])]


class MemorySession(Session):
    """A throwaway conversation that is never written to disk."""

    def __init__(self, name: str = "memory"):
        self.name = name
        self.directory = SESSIONS_DIR
        self.path = SESSIONS_DIR / f"{name}.json"
        self.messages = []
        self.usage = {}

    def save(self) -> None:
        pass

    @contextmanager
    def turn(self, waiting=None, cancel=None):
        yield True

    def clear(self) -> None:
        self.messages = []
        self.usage = {}
