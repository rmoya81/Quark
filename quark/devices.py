"""The devices signed in to `quark web`, each with a key of its own that can be taken back.

A phone signs in by scanning the QR of "Open on your phone": the QR carries a pairing code that
works once and only for a few minutes (`Pairing`), never the computer's own access token. Using it
makes a device key, which the browser keeps as its cookie (or an app sends as
`Authorization: Bearer ...`). The keys are kept in ~/.quark/web-devices.json (0600), only as
SHA-256 hashes: the file alone doesn't sign anyone in.

`quark web --devices` lists them and `quark web --revoke ID` takes one back; the running server
reads the file again when it changes, so a revoked phone is cut off at once, even mid-stream.

Standard library only.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from . import config

PAIR_MINUTES = 5  # a pairing code works once, for this long
KEY_PREFIX = "qd_"  # device keys start with this, the computer's own token never does
TOUCH_EVERY = 600.0  # seconds between writes of a device's "last used"
IDLE_DAYS = 90  # a device key unused this long stops working ("web_device_days"; 0: never)
_UNREAD = (-1, -1)  # a file stamp no real file has: read it again


def devices_path() -> Path:
    return config.CONFIG_DIR / "web-devices.json"


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()


def device_name(user_agent: str) -> str:
    """A short name for a device from its browser's User-Agent ("Pixel 7", "iPhone", "Windows")."""
    agent = user_agent or ""
    model = re.search(r"Android [\d.]+; (?:[a-z]{2}[-_][A-Z]{2}; )?([^;)]+?)(?: Build/[^;)]*)?[;)]", agent)
    if model and model.group(1).strip() not in ("K", "wv"):
        return model.group(1).strip()[:40]
    for mark, name in (
        ("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"),
        ("Macintosh", "Mac"), ("CrOS", "Chromebook"), ("Linux", "Linux"),
    ):
        if mark in agent:
            return name
    return "Device"


class Devices:
    """The device list, read again from disk whenever the file changes (another process, such as
    `quark web --revoke`, may have written it)."""

    def __init__(self, path: Path | None = None, idle_days: float | None = None):
        self.path = path or devices_path()
        # A phone lost or forgotten in a drawer: its key stops working after this many days
        # unused, so a key that leaks later is worth nothing. 0: never.
        self.idle_days = idle_days if idle_days is not None else configured_idle_days()
        self.lock = threading.Lock()
        self._stamp: tuple[int, int] | None = _UNREAD
        self._items: list[dict] = []
        self._by_hash: dict[str, dict] = {}

    # -- file

    def _stat(self) -> tuple[int, int] | None:
        try:
            info = self.path.stat()
        except OSError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def _load(self) -> None:
        """Reads the file if it changed since the last read. Holds self.lock."""
        stamp = self._stat()
        if stamp == self._stamp:
            return
        items: list[dict] = []
        if stamp is not None:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                found = data.get("devices") if isinstance(data, dict) else None
                items = [d for d in found or [] if isinstance(d, dict) and isinstance(d.get("hash"), str)]
            except (OSError, ValueError):
                items = []
        self._stamp = stamp
        self._items = items
        self._by_hash = {d["hash"]: d for d in items}

    def _save(self) -> None:
        """Writes the list (0600, replaced in one step). Holds self.lock."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"devices": self._items}, fh, indent=2)
            fh.write("\n")
        os.replace(temporary, self.path)
        self._stamp = self._stat()
        self._by_hash = {d["hash"]: d for d in self._items}

    # -- use

    def add(self, name: str) -> tuple[dict, str]:
        """A new device: its public record and its key (shown once, never stored)."""
        key = KEY_PREFIX + secrets.token_urlsafe(32)
        now = int(time.time())
        device = {"id": secrets.token_hex(4), "name": (name or "Device")[:60], "hash": _hash(key), "created": now, "last_used": now}
        with self.lock:
            self._stamp = _UNREAD
            self._load()
            self._items.append(device)
            self._save()
        return public(device), key

    def match(self, key: str) -> dict | None:
        """The device this key belongs to, or None. Notes when it was last used, now and then."""
        if not key.startswith(KEY_PREFIX):
            return None
        wanted = _hash(key)
        with self.lock:
            self._load()
            device = next((d for h, d in self._by_hash.items() if hmac.compare_digest(h, wanted)), None)
            if device is None:
                return None
            now = time.time()
            if self._expired(device, now):
                self._drop_expired(now)
                return None
            if now - float(device.get("last_used") or 0) > TOUCH_EVERY:
                device["last_used"] = int(now)
                try:
                    self._stamp = _UNREAD  # write over the latest file, not an old read of it
                    self._load()
                    kept = self._by_hash.get(wanted)
                    if kept is not None:
                        kept["last_used"] = int(now)
                        self._save()
                    else:
                        return None  # revoked between the two reads
                except OSError:
                    pass
            return public(device)

    def list(self) -> list[dict]:
        with self.lock:
            self._load()
            self._drop_expired(time.time())
            return [public(d) for d in self._items]

    def _expired(self, device: dict, now: float) -> bool:
        if not self.idle_days or self.idle_days <= 0:
            return False
        last = float(device.get("last_used") or device.get("created") or 0)
        return now - last > self.idle_days * 86400

    def _drop_expired(self, now: float) -> None:
        """Signs out, for good, the devices unused for longer than idle_days (lock held)."""
        if not any(self._expired(d, now) for d in self._items):
            return
        try:
            self._stamp = _UNREAD
            self._load()
            kept = [d for d in self._items if not self._expired(d, now)]
            if len(kept) != len(self._items):
                self._items = kept
                self._save()
        except OSError:
            pass

    def revoke(self, device_id: str) -> list[dict]:
        """Takes back one device ("all": every one). Returns those it took back."""
        with self.lock:
            self._stamp = _UNREAD
            self._load()
            gone = [d for d in self._items if device_id in ("all", d.get("id"))]
            if gone:
                self._items = [d for d in self._items if d not in gone]
                self._save()
            return [public(d) for d in gone]


def configured_idle_days() -> float:
    value = config.load_saved_config().get("web_device_days", IDLE_DAYS)
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(IDLE_DAYS)


def public(device: dict) -> dict:
    return {key: device.get(key) for key in ("id", "name", "created", "last_used")}


class Pairing:
    """Pairing codes for the QR: each works once, for PAIR_MINUTES. Kept in memory only, so a
    restarted server forgets the codes it showed (a new QR is one click away)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.codes: dict[str, float] = {}

    def new(self) -> str:
        code = secrets.token_urlsafe(18)
        now = time.monotonic()
        with self.lock:
            self.codes = {c: t for c, t in self.codes.items() if t > now}
            self.codes[code] = now + PAIR_MINUTES * 60
        return code

    def use(self, code: str) -> bool:
        with self.lock:
            expires = self.codes.pop(code, None) if isinstance(code, str) else None
        return expires is not None and expires > time.monotonic()


def describe(devices: list[dict]) -> str:
    """The device list for the terminal."""
    if not devices:
        return "No devices signed in with their own key (the computer itself uses the access token)."
    rows = []
    for d in devices:
        used = time.strftime("%Y-%m-%d %H:%M", time.localtime(d.get("last_used") or 0))
        made = time.strftime("%Y-%m-%d", time.localtime(d.get("created") or 0))
        rows.append(f"  {d['id']}  {d['name']:<24} paired {made}, last used {used}")
    return "\n".join(["Devices signed in to `quark web`:", *rows, "Take one back with: quark web --revoke ID (or all)"])
