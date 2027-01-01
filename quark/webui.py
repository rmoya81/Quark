"""`quark web`: the desktop app's interface in a browser, served by Quark itself.

    quark [global options] web [--port 8765] [--host 127.0.0.1] [--open]

It serves the same Svelte UI the desktop app ships (built into quark/web_ui/) and gives each
browser tab its own `quark serve` core, started with the same global options (provider, model,
tool mode...) as this command. The UI talks to its core over plain HTTP: POST requests carry
lines to the core's stdin and a Server-Sent Events stream carries its stdout lines back. This is
the job the Rust shell does in the desktop app (desktop/src-tauri/src/core.rs).

Security: it listens on 127.0.0.1 only unless told otherwise, and every request needs a random
token. The URL printed at startup carries it once (`/?token=...`); the server then swaps it for
an HttpOnly, SameSite=Strict cookie, so other web sites can't drive the agent from the user's
browser. A link from another app or site arrives without that cookie; the page served then asks
again by itself only for the bare address or a link Quark signed (`sign_link`: the QR's redirect,
Telegram's /web), and otherwise shows the folder and session the link picks and waits for a click,
so no other site can open Quark signed in where it likes. Requests whose Host header isn't the address we serve on are refused (DNS rebinding);
--allow-host / "web_allow_hosts" add exact names for a trusted proxy such as `tailscale serve`.
Other devices (a phone) sign in with a key of their own instead (quark/devices.py): the QR carries a
pairing code that works once, and each device can be signed out alone (--devices, --revoke).
Push notices go to the phone through ntfy ("web_notify", see Notifier). The HTTP API is in
docs/remote-api.md.

Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import html
import json
import mimetypes
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
import zlib
from collections import deque
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from . import __version__, config
from . import webpush
from .relay import RELAY_PEER
from .devices import PAIR_MINUTES, Devices, Pairing, describe, device_name
from .schedule import Scheduler
from .speech import where as speech_where
from .voice import ready as voice_ready
from .updates import WebUpdates, check_in_background as check_for_updates, restart as restart_after_update

STATIC_DIR = Path(__file__).with_name("web_ui")
RELAY_LINK = "quark://relay"  # _phone_url's answer when the phone comes through the relay
_LOOPBACK_HOST = re.compile(r"(?:localhost|127\.0\.0\.1)(?::\d{1,5})?")
CHILD_ENV = "QUARK_WEB_CORE_ARGS"  # set on the child: run `serve` with these parsed options
COOKIE = "quark_web_token"
# Kept this long after the last visit. Without it the cookie ends with the browser, which a phone
# closes by itself, and the next visit needed the URL with the token again.
COOKIE_DAYS = 30
NO_ACCESS = (
    "Open the URL that `quark web` printed in the terminal (it carries the access token), "
    "or scan the QR of \"Open on your phone\" again."
)
# A page opened from another app (a QR code, a chat) arrives without the Strict cookie even when the
# browser has it. Asking again from a page of our own sends it; without one, this says what to do.
# Only for the bare address or a link Quark signed: see CONFIRM_PAGE for any other.
# Asks again at most once per address every 5 s, so a browser without the cookie isn't sent round
# in circles: the second time it says what to do instead.
_RETRY_GUARD = """
function retriedJustNow(mark) {
  let last = {};
  try {
    last = JSON.parse(sessionStorage.quarkRetry || "{}");
    if (mark) sessionStorage.quarkRetry = JSON.stringify({ url: location.href, at: Date.now() });
  } catch { return true; }
  return last.url === location.href && Date.now() - last.at < 5000;
}
"""
PAIR_USED = "This pairing code has already been used or has expired. Make a new QR on the computer (Open on your phone)."
# An app added to the iPhone's Home Screen has a cookie jar of its own, and a scanned QR opens
# Safari, not the app: so the app can be signed in with the QR's link pasted here instead.
_PASTE_PAIR = """
<form id="pf" style="margin-top: 1.5rem"><label for="pl">Quark added to your Home Screen (iPhone, iPad)?
Sign it in with a pairing link: make a QR with "Open on your phone" (or run <code>quark web --pair</code>), copy its link
without opening it (in the Camera, touch and hold the link shown under the QR, then Copy) and paste it here:</label>
<input id="pl" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="https://…?pair=…"
 style="display: block; box-sizing: border-box; width: 100%; font: inherit; padding: .5rem; margin: .5rem 0">
<button style="font: inherit; padding: .5rem 1.25rem">Sign in</button><p id="pe" role="alert"></p></form>"""
_PASTE_SCRIPT = """
document.getElementById("pf").onsubmit = async (event) => {
  event.preventDefault();
  const text = document.getElementById("pl").value.trim();
  const shown = document.getElementById("pe");
  let code = text;
  try { code = new URL(text).searchParams.get("pair") || ""; } catch {}
  if (!code) { shown.textContent = "That isn't a Quark pairing link."; return; }
  try {
    const res = await fetch("/api/pair", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code }) });
    if (res.ok) return location.replace("/");
    shown.textContent = res.status === 403 ? %s : "Couldn't sign in (" + res.status + ").";
  } catch { shown.textContent = "Couldn't reach Quark."; }
};
""" % json.dumps(PAIR_USED)
_RETRY_SCRIPT = _RETRY_GUARD + """
if (!retriedJustNow(true)) location.replace(location.href);
else document.getElementById("m").hidden = false;
""" + _PASTE_SCRIPT
_PAGE_STYLE = "font: 16px/1.5 system-ui; margin: 2rem; max-width: 40rem"
RETRY_PAGE = f"""<!doctype html><html><head><meta charset="utf-8"><title>Quark</title>
<meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="{_PAGE_STYLE}"><div id="m" hidden><p>{NO_ACCESS}</p>{_PASTE_PAIR}</div><noscript>{NO_ACCESS}</noscript>
<script>{_RETRY_SCRIPT}</script></body></html>""".encode("utf-8")
# Any other link from outside (one that picks a folder or a session) could come from any web site:
# going on by itself would open Quark signed in where that site chose. So it shows where the link
# leads and goes on only when the user clicks (a click on our own page sends the cookie).
_CONFIRM_TEMPLATE = """<!doctype html><html><head><meta charset="utf-8"><title>Quark</title>
<meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="{style}"><div id="ask"><p>A link wants to open Quark here:</p><ul>{items}</ul>
<p><button id="go" style="font: inherit; padding: .5rem 1.25rem">Open</button>
&nbsp; <a href="/">Open Quark without it</a></p>
<p style="color: #666">If you didn't just open a Quark link yourself, close this page.</p></div>
<p id="m" hidden>{no_access}</p><noscript>{no_access}</noscript>
<script>{guard}
if (retriedJustNow(false)) {{
  document.getElementById("ask").hidden = true;
  document.getElementById("m").hidden = false;
}}
document.getElementById("go").onclick = () => {{
  retriedJustNow(true);
  location.replace(location.href);
}};
</script></body></html>"""
# Pages without the cookie must not be shown inside another site's frame (to be clicked unseen).
NO_FRAMES = {"X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'"}
# The app page may load nothing from anywhere else. Above all images: a Markdown image the model
# writes (perhaps told to by a file or web page it read) would otherwise reach any server, with
# whatever the model put in its address. Same rules as the desktop app (tauri.conf.json).
APP_CSP = (
    "default-src 'self'; script-src 'self' 'nonce-{nonce}'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; media-src 'self' blob:; "
    "frame-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


# The frame a plugin's panel runs in (desktop/web/panel-frame.html; see quark.plugins.Panel): an
# origin of its own (sandbox), so it can't read the cookie, storage or the page around it, and no
# network, so it can't reach the API or send what it shows anywhere. Same as the desktop app's.
PANEL_FRAME = "panel-frame.html"
PANEL_CSP = (
    "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:; media-src data: blob:; connect-src 'none'; "
    "form-action 'none'; base-uri 'none'; frame-ancestors 'self'"
)


def computer_name() -> str:
    """This computer's short name ("ptmoyar", not "ptmoyar.tail1234.ts.net"), as people know it."""
    return socket.gethostname().split(".")[0] or "Quark"


def app_csp(nonce: str) -> str:
    return APP_CSP.format(nonce=nonce)


# What the phone needs to install the page as an app, before it has signed in: the browser fetches
# the manifest without cookies. Nothing in them is private (desktop/web/).
PUBLIC_FILES = frozenset({"/manifest.webmanifest", "/sw.js", "/offline.html", "/offline.js"})
PUBLIC_DIRS = ("/icons/",)
# Added to the app page's <head> as `quark web` serves it (the desktop app has no use for them).
APP_HEAD = (
    '<link rel="manifest" href="/manifest.webmanifest">'
    '<link rel="icon" href="/icons/icon-192.png" sizes="192x192">'
    '<link rel="apple-touch-icon" href="/icons/apple-touch-icon.png">'
    '<meta name="theme-color" content="#fbfbfd" media="(prefers-color-scheme: light)">'
    '<meta name="theme-color" content="#0e0e13" media="(prefers-color-scheme: dark)">'
    '<meta name="mobile-web-app-capable" content="yes">'
    '<meta name="apple-mobile-web-app-capable" content="yes">'
    '<meta name="apple-mobile-web-app-status-bar-style" content="default">'
)
# Worth compressing on the way to a phone: text. Images are compressed already.
COMPRESSIBLE = ("text/", "application/javascript", "application/json", "application/manifest+json", "image/svg+xml")
MIN_COMPRESS = 1024  # bytes: below this gzip saves next to nothing


def accepts_gzip(header: str | None) -> bool:
    """Whether an Accept-Encoding header takes gzip (and doesn't refuse it with q=0)."""
    for part in (header or "").split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() in ("gzip", "*"):
            q = params.strip().lower()
            return not (q.startswith("q=") and q[2:].strip() in ("0", "0.0", "0.00", "0.000"))
    return False


class StaticFiles:
    """The built interface's files, read once per change on disk, with their ETag and gzip copy:
    a phone that opens the app again asks "still this one?" and gets 304, not 380 KB again."""

    def __init__(self):
        self.lock = threading.Lock()
        self.cache: dict[Path, tuple[float, int, bytes, str, bytes | None]] = {}

    def get(self, target: Path) -> tuple[bytes, str, bytes | None]:
        info = target.stat()
        with self.lock:
            hit = self.cache.get(target)
            if hit and hit[0] == info.st_mtime and hit[1] == info.st_size:
                return hit[2], hit[3], hit[4]
        body = target.read_bytes()
        etag = '"' + hashlib.sha256(body).hexdigest()[:20] + '"'
        kind = mimetypes.guess_type(target.name)[0] or ""
        packed = gzip_bytes(body) if len(body) >= MIN_COMPRESS and kind.startswith(COMPRESSIBLE) else None
        with self.lock:
            self.cache[target] = (info.st_mtime, info.st_size, body, etag, packed)
        return body, etag, packed


def gzip_bytes(body: bytes) -> bytes:
    packer = zlib.compressobj(6, zlib.DEFLATED, 31)  # 31: gzip header
    return packer.compress(body) + packer.flush()


mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("application/javascript", ".js")  # some systems map .js to text/plain


LINK_LIFETIME = 7 * 86400  # seconds a signed link opens without a click (then it asks)
_LINK_FIELDS = ("exp", "sig")


def _link_mac(token: str, params: dict[str, str]) -> str:
    message = "\n".join(f"{k}={params[k]}" for k in sorted(params) if k != "sig")
    digest = hmac.new(token.encode("utf-8"), b"quark-web-link\n" + message.encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:18]).decode("ascii")


def sign_link(token: str, params: dict[str, str], now: float | None = None) -> dict[str, str]:
    """`params` plus "exp" and "sig": a link `quark web` opens without asking for a click, as
    long as it's used within LINK_LIFETIME and the access token hasn't changed. The signature
    doesn't sign anyone in: the browser still needs the cookie."""
    signed = {k: str(v) for k, v in params.items() if k not in _LINK_FIELDS}
    signed["exp"] = str(int((time.time() if now is None else now) + LINK_LIFETIME))
    signed["sig"] = _link_mac(token, signed)
    return signed


def link_is_signed(token: str, params: dict[str, str]) -> bool:
    try:
        fresh = int(params.get("exp", "")) >= time.time()
    except ValueError:
        return False
    given = params.get("sig", "").encode("utf-8", "replace")  # bytes: any text may come in a URL
    return fresh and hmac.compare_digest(given, _link_mac(token, params).encode("ascii"))


def read_token() -> str | None:
    """The saved access token of `quark web` (see _saved_token), or None; never creates one."""
    try:
        token = (config.CONFIG_DIR / "web-token").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return token if len(token) >= 32 else None


def confirm_page(params: dict[str, str]) -> bytes:
    labels = {"workspace": "Folder", "session": "Session"}
    items = "".join(
        f"<li>{html.escape(labels.get(k, k))}: <code>{html.escape(v)}</code></li>"
        for k, v in params.items()
        if k not in _LINK_FIELDS
    )
    page = _CONFIRM_TEMPLATE.format(style=_PAGE_STYLE, items=items, no_access=NO_ACCESS, guard=_RETRY_GUARD)
    return page.encode("utf-8", "replace")


_PAIR_TEMPLATE = """<!doctype html><html><head><meta charset="utf-8"><title>Quark</title>
<meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="{style}"><p id="m">Signing this device in…</p>
<script nonce="{nonce}">
const code = new URLSearchParams(location.search).get("pair");
fetch("/api/pair", {{ method: "POST", headers: {{ "Content-Type": "application/json" }}, body: JSON.stringify({{ code }}) }})
  .then(async (res) => {{
    if (res.ok) return location.replace("/");
    document.getElementById("m").textContent = res.status === 403 ? {used} : "Couldn't sign in (" + res.status + ").";
  }})
  .catch(() => {{ document.getElementById("m").textContent = "Couldn't reach Quark."; }});
</script></body></html>"""


def pair_page(code: str) -> tuple[bytes, str, dict[str, str]]:
    """The page a scanned QR opens: it hands the pairing code to /api/pair from a script, so a
    link preview that only fetches the address can't use the code up, and the cookie is then
    set by a request of our own page (a SameSite=Strict cookie set on a link from the camera app
    wouldn't be sent on the next step)."""
    nonce = secrets.token_urlsafe(16)
    page = _PAIR_TEMPLATE.format(style=_PAGE_STYLE, nonce=nonce, used=json.dumps(PAIR_USED))
    policy = f"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-{nonce}'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    return page.encode("utf-8"), "text/html; charset=utf-8", {"Content-Security-Policy": policy, "X-Frame-Options": "DENY"}


API_VERSION = 2  # GET /api/state says it: what docs/remote-api.md describes
HEARTBEAT = 15.0  # seconds between SSE keep-alive comments
REVOKE_CHECK = 1.0  # seconds: how often an open stream checks its device wasn't revoked
ORPHAN_GRACE = 120.0  # an idle core nobody follows is stopped after this many seconds
MAX_ANSWERING = 3  # conversations a page may have answering at once, unless set otherwise
MAX_ANSWERING_TOP = 12  # each is a process of its own: more than this is a typo
MAX_BODY = 64 * 1024 * 1024  # pasted images travel inside `send` requests
# Before a request shows it's signed in (the pairing code, a webhook), the server reads at most
# this much of its body: a stranger who can reach the address mustn't make it hold 64 MB a request.
PUBLIC_BODY = 1024 * 1024


# ---------------------------------------------------------------------------- the child core


def child_args() -> argparse.Namespace | None:
    """The options a core started by `quark web` should serve with, or None if this isn't one."""
    raw = os.environ.pop(CHILD_ENV, None)  # so the agent's own shell commands don't inherit it
    if not raw:
        return None
    return argparse.Namespace(**json.loads(raw))


# `python -m quark` would look in the current folder first: run from a checkout of Quark (or any
# folder with a quark/ in it), the cores would load that code instead of this one's.
CORE_BOOTSTRAP = (
    "import runpy, sys; root = sys.argv.pop(1); sys.path[:] = [p for p in sys.path if p]; "
    "root in sys.path or sys.path.insert(0, root); runpy.run_module('quark', run_name='__main__', alter_sys=True)"
)


def core_command() -> list[str]:
    """How to start Quark again: the frozen executable itself, or this Python with this same code."""
    custom = os.environ.get("QUARK_CORE_COMMAND")  # development: e.g. "/path/python -m quark"
    if custom:
        return custom.split()
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-c", CORE_BOOTSTRAP, str(Path(__file__).resolve().parent.parent)]


def _forwarded_args(args: argparse.Namespace, workspace: str, session: str | None = None) -> str:
    options = {k: v for k, v in vars(args).items() if _jsonable(v)}
    for key in ("host", "port", "open", "web", "idle_exit", "new_token", "devices", "revoke", "notify", "pair", "max_answering"):
        options.pop(key, None)
    options["command"] = "serve"
    options["workspace"] = workspace
    if session:
        options["session"] = session
    return json.dumps(options)


def start_session(workspace: str, session: object, fresh: object = False) -> str | None:
    """The conversation a page asks its new core to start on (POST /api/start): the one it had
    on screen before the core was lost, or the one it reopens. Only a valid name, and only one
    that's saved in that folder, unless `fresh` (a new one nothing was written to yet); otherwise
    None, and the core starts where it always does."""
    if not isinstance(session, str) or not session:
        return None
    from .session import validate_name, workspace_dir

    try:
        name = validate_name(session)
    except ValueError:
        return None
    if fresh is True or (workspace_dir(Path(workspace)) / f"{name}.json").is_file():
        return name
    return None


def _jsonable(value) -> bool:
    try:
        json.dumps(value)
        return True
    except (TypeError, ValueError):
        return False


# Requests that would move a core to another conversation. While more than one page shows the
# core's conversation they're refused (code "shared"): the page asking opens it in a core of its own.
SWITCHING = frozenset({"open_session", "new_session", "fork", "clone", "fork_from"})
# Requests that rewrite the conversation in place: the other pages are told to read it again.
REWRITING = frozenset({"rewind", "undo", "edit_from"})
LOG_LINES = 20_000  # lines each core keeps for pages that reconnect (`Last-Event-ID`, `?since=`)
# Events worth parsing to follow a core's state; the rest (mostly streamed text) pass untouched.
_WATCHED = ('"turn_', '"job_', '"approval_', '"ready"', '"session_changed"', '"status"')


# Streamed text comes a few characters per event. Joined for this long (seconds) it goes to the
# pages as one event: several times fewer bytes on a phone's connection, and still smooth.
DELTA_WINDOW = 0.06
_JOINED = ('{"event": "delta", ', '{"event": "reasoning", ')


def _event_line(event: str, **data) -> str:
    return json.dumps({"event": event, "data": data})


class Core:
    """One `quark serve` process, the pages (clients) attached to it, and a numbered log of what
    it has written, so a page that lost its connection picks up where it left off and several
    pages can follow the same core. Replies go only to the page that asked."""

    def __init__(self, args: argparse.Namespace, workspace: str, core_id: str = "", session: str | None = None):
        env = dict(os.environ)
        env[CHILD_ENV] = _forwarded_args(args, workspace, session)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.id = core_id or secrets.token_hex(8)
        self.workspace = workspace
        self.process = subprocess.Popen(
            [*core_command(), "serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
            env=env,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=flags,
        )
        self.log: deque[tuple[int, str | None, str | None, str, str]] = deque(maxlen=LOG_LINES)
        self.seq = 0
        self.changed = threading.Condition()
        self.write_lock = threading.Lock()
        self.clients: set[str] = set()
        self.last_seen = time.monotonic()
        self.listening = 0
        self.streaming: dict[str, int] = {}  # client -> its open event streams
        self.client_seen: dict[str, float] = {}  # client -> when it last had a stream open
        self.starter: str | None = None  # the page that started it, until its first stream
        self.started = time.monotonic()
        self.on_event: Callable[[Core, str, dict], None] | None = None  # set by Cores
        self.session: str | None = None
        self.on_session: Callable[[Core], None] | None = None  # set by Cores
        self.owner_of: Callable[[Core, str], Core | None] | None = None  # set by Cores
        self._working = False
        self._turn_seq = 0  # the log entry the task in progress started at
        self._approvals: set[str] = set()
        self.last_approval: str | None = None  # the newest permission waiting (for a notice's Deny)
        self.last_question: str = ""  # what it asks, for a notice that says it
        self._asked: dict[tuple[str, str], str] = {}  # (client, request id) -> method
        self._text: tuple[str, str, list[str]] | None = None  # (event, turn, pieces) not logged yet
        self.turn: str | None = None  # the last turn that started
        self.labels: dict[str, str] = {}  # turn -> what started it (a scheduled task, a webhook)
        self.pending_labels: list[tuple[str, str]] = []  # (text sent, label) until its turn starts
        threading.Thread(target=self._pump, daemon=True).start()

    # -- output

    def _pump(self) -> None:
        for line in self.process.stdout:
            self._receive(line.rstrip("\n"))
        self._flush_text()
        self.process.wait()
        self._working = False
        self._approvals.clear()
        self.append("exit", json.dumps({"code": self.process.returncode}))

    def append(self, kind: str, data: str, to: str | None = None, besides: str | None = None) -> int:
        """Adds an entry to the log: for every page, only for `to`, or for all but `besides`."""
        with self.changed:
            self.seq += 1
            self.log.append((self.seq, to, besides, kind, data))
            self.changed.notify_all()
            return self.seq

    def _receive(self, line: str) -> None:
        if line.startswith(_JOINED) and self._join_text(line):
            return
        self._flush_text()  # what was streamed before this goes first
        if line.startswith('{"id"'):
            return self._reply(line)
        if not any(mark in line for mark in _WATCHED):
            self.append("line", line)
            return
        try:
            message = json.loads(line)
            event, data = message.get("event"), message.get("data") or {}
        except (ValueError, AttributeError):
            self.append("line", line)
            return
        seq = self.append("line", line)
        self._note(event, data, seq)

    def _join_text(self, line: str) -> bool:
        """Keeps a piece of streamed text (`delta`, `reasoning`) to send with the ones that follow
        within DELTA_WINDOW, as one event. False for one it can't join (then it goes as it is)."""
        try:
            message = json.loads(line)
            event, data = message["event"], message["data"]
        except (ValueError, KeyError, TypeError):
            return False
        if not isinstance(data, dict) or set(data) != {"turn", "text"} or not isinstance(data["text"], str):
            return False
        start = False
        with self.changed:
            if self._text and self._text[:2] != (event, data["turn"]):
                self._flush_locked()
            if self._text is None:
                self._text = (event, data["turn"], [])
                start = True
            self._text[2].append(data["text"])
        if start:
            timer = threading.Timer(DELTA_WINDOW, self._flush_text)
            timer.daemon = True
            timer.start()
        return True

    def _flush_text(self) -> None:
        with self.changed:
            self._flush_locked()

    def _flush_locked(self) -> None:
        if self._text is None:
            return
        event, turn, pieces = self._text
        self._text = None
        line = json.dumps({"event": event, "data": {"turn": turn, "text": "".join(pieces)}}, ensure_ascii=False)
        self.seq += 1
        self.log.append((self.seq, None, None, "line", line))
        self.changed.notify_all()

    def _reply(self, line: str) -> None:
        """A reply: back to the page that asked, with the id it gave."""
        try:
            message = json.loads(line)
            tagged = message.get("id")
        except (ValueError, AttributeError):
            return
        if not (isinstance(tagged, list) and len(tagged) == 2 and isinstance(tagged[0], str)):
            self.append("line", line)  # not one of ours (none should be)
            return
        client, message["id"] = tagged
        method = self._asked.pop((client, json.dumps(message["id"])), None)
        self.append("line", json.dumps(message), to=client)
        if method in REWRITING and "error" not in message:
            self.append("line", _event_line("session_updated"), besides=client)

    def _note(self, event: str | None, data: dict, seq: int) -> None:
        """Follows the tasks, permissions and conversation of this core from its events."""
        if event in ("turn_start", "job_start"):
            if event == "turn_start":
                self.turn = str(data.get("turn"))
                shown = str(data.get("text") or "").strip()[:200]
                for i, (text, label) in enumerate(self.pending_labels):
                    if text[:200] == shown:
                        self.labels[self.turn] = label
                        del self.pending_labels[i]
                        break
            if not self.busy:
                self._turn_seq = seq
            self._working = True
        elif event in ("turn_end", "job_end"):
            self._working = False
            self.last_seen = time.monotonic()  # the grace period starts when the work ends
        elif event == "approval_request":
            self._approvals.add(str(data.get("id")))
            self.last_approval = str(data.get("id"))
            detail = str(data.get("detail") or "").strip().splitlines()
            self.last_question = " ".join([str(data.get("question") or ""), *(detail[:1])]).strip()[:300]
        elif event == "approval_done":
            self._approvals.discard(str(data.get("id")))
            if self.last_approval not in self._approvals:
                self.last_approval = next(iter(self._approvals), None)
        if self.on_event and event in ("approval_request", "turn_end", "job_end"):
            self.on_event(self, event, data)
        if event in ("ready", "session_changed", "status"):
            session = data.get("session")
            if isinstance(session, str) and session and session != self.session:
                self.session = session
                if self.on_session:
                    self.on_session(self)

    @property
    def busy(self) -> bool:
        """In the middle of a task, or waiting for a permission."""
        return (self._working or bool(self._approvals)) and self.process.poll() is None

    @property
    def resume_from(self) -> int:
        """Where a page that attaches now should start reading: the start of the task in progress
        (to show it as it happened), or the end."""
        with self.changed:
            return self._turn_seq - 1 if self.busy and self._turn_seq else self.seq

    def entries(self, client: str, after: int, timeout: float) -> tuple[list[tuple[int, str, str]], bool]:
        """The entries for `client` after `after`, waiting up to `timeout` for one, and whether
        some it needed have already left the log."""
        deadline = time.monotonic() + timeout
        with self.changed:
            while True:
                lost = bool(self.log) and self.log[0][0] > after + 1
                found = [
                    (seq, kind, data)
                    for seq, to, besides, kind, data in self.log
                    if seq > after and (to is None or to == client) and besides != client
                ]
                if found or lost:
                    return found, lost
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return [], False
                self.changed.wait(remaining)

    # -- input

    def send(self, client: str, line: str) -> None:
        """A request from a page. Its id is tagged with the page's, so the reply finds its way
        back; one that would move a shared core to another conversation is refused here."""
        try:
            message = json.loads(line)
        except ValueError:
            message = None
        if isinstance(message, dict) and "id" in message:
            method = message.get("method")
            refusal = None
            if method in SWITCHING and len(self.clients) > 1:
                refusal = {"message": "Another screen has this conversation open.", "code": "shared"}
            elif method == "open_session" and self.owner_of:
                name = (message.get("params") or {}).get("name") if isinstance(message.get("params"), dict) else None
                other = self.owner_of(self, name) if isinstance(name, str) else None
                if other is not None:  # open in another core: this page follows that one instead
                    refusal = {"message": "That conversation is open on another screen.", "code": "owned", "core": other.id}
            if refusal is not None:
                self.append("line", json.dumps({"id": message["id"], "error": refusal}), to=client)
                return
            self._asked[(client, json.dumps(message["id"]))] = str(method)
            message["id"] = [client, message["id"]]
            line = json.dumps(message)
        self._write(line)

    def _write(self, line: str) -> None:
        with self.write_lock:
            if self.process.poll() is None:
                self.process.stdin.write(line.replace("\n", " ").rstrip() + "\n")
                self.process.stdin.flush()

    def stop(self) -> None:
        if self.process.poll() is None:
            try:
                self.process.stdin.close()
            except OSError:
                pass
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.terminate()


class Cores:
    """Every core of `quark web`, and which one each page (client id) is attached to. A core
    outlives its pages while it's working; one conversation has at most one core."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.cores: dict[str, Core] = {}  # core id -> core
        self.attached: dict[str, str] = {}  # client id -> core id
        self.visible: dict[str, bool] = {}  # client id -> whether its page is on screen
        self.notifier: Notifier | None = None  # set by WebServer
        self.lock = threading.RLock()
        threading.Thread(target=self._reap, daemon=True).start()

    def watched(self, core: Core) -> bool:
        """Someone is looking at this core right now: a page of it that's on screen (or hasn't
        said otherwise) with its event stream open. Then a push to the phone would only repeat it."""
        with self.lock:
            return any(self.visible.get(client, True) for client, open_ in core.streaming.items() if open_)

    def left(self, core: Core) -> None:
        """A page of this core went off screen or lost its stream. If a permission is still
        waiting and nobody is back shortly after (a reload is), the phone is told."""
        if self.notifier is None or not core._approvals:
            return

        def check() -> None:
            if core._approvals and not self.watched(core) and core.process.poll() is None:
                self.notifier.tell(core, "approval")

        timer = threading.Timer(LEFT_GRACE, check)
        timer.daemon = True
        timer.start()

    def _event(self, core: Core, event: str, data: dict) -> None:
        if self.notifier is None or self.watched(core):
            return
        if event == "approval_request":
            self.notifier.tell(core, "approval")
        elif data.get("error"):
            self.notifier.tell(core, "error")
        elif event == "turn_end" and not data.get("cancelled"):
            self.notifier.tell(core, "done")

    def describe(self) -> list[dict]:
        """The running cores, for GET /api/cores (an app's list of what's going on)."""
        with self.lock:
            cores = list(self.cores.values())
        return [
            {
                "core": core.id, "workspace": core.workspace, "session": core.session, "busy": core.busy,
                "approvals": len(core._approvals), "waiting": core.last_approval, "pages": len(core.clients),
                "question": core.last_question if core._approvals else "",
                "running": core.process.poll() is None,
                "streams": core.listening,  # event streams open on it now
            }
            for core in cores
        ]

    def start(self, client: str, workspace: str, session: str | None = None, fresh: bool = False) -> Core:
        path = Path(workspace).expanduser()
        if not path.is_dir():
            raise ValueError(f"Not a folder: {workspace}")
        resolved = str(path.resolve())
        core = Core(self.args, resolved, session=start_session(resolved, session, fresh))
        core.on_session = self._claimed
        core.on_event = self._event
        core.owner_of = lambda asking, session: self.owner(asking.workspace, session, besides=asking)
        with self.lock:
            self.detach(client)
            self.cores[core.id] = core
            self.attached[client] = core.id
            core.starter = client
            core.clients.add(client)
            core.client_seen[client] = time.monotonic()
        return core

    def attach(self, client: str, core_id: str) -> dict:
        """Puts `client` on an existing core (another page's): it then sees what that page sees."""
        with self.lock:
            core = self.cores.get(core_id)
            if core is None or core.process.poll() is not None:
                raise LookupError("That conversation's core has stopped.")
            if self.attached.get(client) != core_id:
                self.detach(client)
                self.attached[client] = core_id
                core.clients.add(client)
                core.client_seen[client] = time.monotonic()
            core.last_seen = time.monotonic()
            return {"core": core.id, "since": core.resume_from, "busy": core.busy, "session": core.session}

    def owner(self, workspace: str, session: str, besides: Core | None = None) -> Core | None:
        with self.lock:
            for core in self.cores.values():
                if (
                    core is not besides and core.session == session and core.workspace == workspace
                    and core.process.poll() is None
                ):
                    return core
        return None

    def _claimed(self, core: Core) -> None:
        """`core` has just opened a conversation. If another core already had it open, its pages
        are told to attach to that one instead (two cores would overwrite each other's file)."""
        other = self.owner(core.workspace, core.session or "", besides=core)
        if other is not None:
            core.append("line", _event_line("session_shared", core=other.id, session=core.session))

    def get(self, client: str) -> Core | None:
        with self.lock:
            core_id = self.attached.get(client)
            return self.cores.get(core_id) if core_id else None

    def state(self) -> dict:
        """How many cores are running and whether any of them is in the middle of a task."""
        with self.lock:
            cores = list(self.cores.values())
        return {"pages": len(cores), "busy": any(core.busy for core in cores)}

    def detach(self, client: str, force: bool = False) -> None:
        """Takes `client` off its core. The core stops if no page is left on it and it isn't
        working (or `force`: the user chose to stop it); a working one goes on, and the reaper
        stops it once it's done."""
        with self.lock:
            core_id = self.attached.pop(client, None)
            self.visible.pop(client, None)
            core = self.cores.get(core_id) if core_id else None
            if core is None:
                return
            core.clients.discard(client)
            core.client_seen.pop(client, None)
            core.last_seen = time.monotonic()
            if core.clients or (core.busy and not force):
                return
            del self.cores[core.id]
        core.stop()

    stop = detach

    def _drop(self, core: Core) -> None:
        with self.lock:
            if self.cores.get(core.id) is not core:
                return
            del self.cores[core.id]
            for client in list(core.clients):
                if self.attached.get(client) == core.id:
                    del self.attached[client]
            core.clients.clear()
        core.stop()

    def stop_all(self) -> None:
        with self.lock:
            cores, self.cores, self.attached = list(self.cores.values()), {}, {}
        for core in cores:
            core.stop()

    def _forget_gone_pages(self, now: float) -> None:
        """Takes off a core the pages that left without saying so (a phone's browser or the
        Android app closed by the system sends nothing) while another page still follows it.
        Counted, they made the core look shared for good: every other conversation opened from
        that page then needed a core of its own, and it said "also open on another screen"."""
        with self.lock:
            for core in self.cores.values():
                if not core.streaming:
                    continue  # nobody is there: the page may come back to it (see below)
                for client in list(core.clients):
                    if client in core.streaming:
                        continue
                    if now - core.client_seen.get(client, core.started) > ORPHAN_GRACE:
                        core.clients.discard(client)
                        core.client_seen.pop(client, None)
                        if self.attached.get(client) == core.id:
                            del self.attached[client]
                        self.visible.pop(client, None)

    def _reap(self) -> None:
        """Stops the cores nobody has followed for a while, once they aren't working: a page
        that's closed, or a phone that went to sleep, doesn't stop a task halfway."""
        while True:
            time.sleep(5)
            now = time.monotonic()
            self._forget_gone_pages(now)
            with self.lock:
                gone = [
                    core for core in self.cores.values()
                    if (core.process.poll() is not None and core.listening == 0)
                    or (core.listening == 0 and not core.busy and now - core.last_seen > ORPHAN_GRACE)
                ]
            for core in gone:
                self._drop(core)


# ---------------------------------------------------------------------------- push


NOTICES = {  # kind -> (title, text, ntfy priority, ntfy tags). No content of the conversation.
    "approval": ("Quark needs your OK", "A step is waiting for your permission.", "high", "warning"),
    "done": ("Quark finished", "The task is done.", "default", "white_check_mark"),
    "error": ("Quark stopped", "The task ended with an error.", "default", "x"),
}
# The same notices in the other languages of the screen. ntfy can't ask the phone which
# language it uses, so they go in the one the web page was last seen in ("web_language").
NOTICE_WORDS = {
    "es": {
        "approval": ("Quark necesita tu permiso", "Un paso espera tu permiso."),
        "done": ("Quark ha terminado", "La tarea está hecha."),
        "error": ("Quark se ha parado", "La tarea terminó con un error."),
    },
    "ca": {
        "approval": ("Quark necessita el teu permís", "Un pas espera el teu permís."),
        "done": ("Quark ha acabat", "La tasca està feta."),
        "error": ("Quark s'ha aturat", "La tasca ha acabat amb un error."),
    },
}
LANGUAGES = ("en", "es", "ca")
NOTIFY_GAP = 15.0  # seconds: at most one push of each kind per core in this time
LEFT_GRACE = 10.0  # seconds after a page leaves with a permission waiting before the phone is told


NOTICE_CLIENT = "notice"  # the client id requests from a notice's buttons go with (POST /api/answer)


class Notifier:
    """Pushes to the phone through ntfy (https://ntfy.sh or a server of your own): "web_notify"
    in ~/.quark/config.json is the topic's URL, "web_notify_token" an optional access token for
    it. And through Web Push, to the browsers that turned notices on in the installed app (see
    quark/webpush.py). Only when nobody is looking at that conversation (see Cores.watched), and
    saying no more than what happened: on a public ntfy server anyone who knows the topic reads
    it. Tapping it opens the conversation, through the web address ("web_url") when there is one."""

    def __init__(
        self,
        url: str | None,
        token: str | None,
        link: Callable[[Core], str | None],
        push: "webpush.WebPush | None" = None,
        page_link: Callable[[Core], str] | None = None,
        alive: Callable[[str], bool] = lambda device: True,
    ):
        self.url = url
        self.token = token
        self.link = link
        self.push = push
        self.page_link = page_link
        self.alive = alive
        self.last: dict[tuple[str, str], float] = {}
        self.lock = threading.Lock()
        self.failed = False

    def tell(self, core: Core, kind: str) -> None:
        now = time.monotonic()
        with self.lock:
            if now - self.last.get((core.id, kind), -NOTIFY_GAP) < NOTIFY_GAP:
                return
            self.last[(core.id, kind)] = now
        title, text, priority, tags = NOTICES[kind]
        # ntfy shows what it's sent as it is, so it goes in the page's language. Web Push
        # carries the English below, and the phone and the browser write their own.
        ntfy_title, ntfy_text = NOTICE_WORDS.get(notice_language(), {}).get(kind, (title, text))
        place = Path(core.workspace).name
        where = [core.labels.get(core.turn or ""), place if place.isascii() else ""]
        where = ", ".join(w for w in where if w)
        named = f"{text} ({where})" if where else text
        # ntfy: no names unless asked ("web_notify_names"), since on a public server anyone who
        # knows the topic reads it. Web Push is encrypted for your own browser: names always.
        body = f"{ntfy_text} ({where})" if where and notify_names() else ntfy_text
        if self.url:
            if not ntfy_title.isascii():  # urllib sends headers as Latin-1; ntfy reads RFC 2047
                ntfy_title = f"=?UTF-8?B?{base64.b64encode(ntfy_title.encode('utf-8')).decode('ascii')}?="
            headers = {"Title": ntfy_title, "Priority": priority, "Tags": tags}
            link = self.link(core)
            if link:
                headers["Click"] = link
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            threading.Thread(target=self._post, args=(body, headers), daemon=True).start()
        if self.push is not None:
            notice = {
                "title": title,
                "body": named,
                "tag": f"quark-{core.id}",  # one notice per conversation: the newest replaces the last
                "url": self.page_link(core) if self.page_link else "/",
                "urgent": kind == "approval",
                # The phone and the browser write the notice in their own language from these;
                # title and body are the English fallback for older apps.
                "kind": kind,
                "where": where,
            }
            if kind == "approval" and core.last_approval:
                # For a Deny button on the notice (POST /api/answer). Web Push only: it's
                # encrypted for your own devices, unlike a public ntfy topic.
                notice["core"] = core.id
                notice["approval"] = core.last_approval
            threading.Thread(target=self.push.send, args=(notice, self.alive), daemon=True).start()

    def _post(self, body: str, headers: dict[str, str]) -> None:
        try:
            with urlopen(Request(self.url, data=body.encode("utf-8"), headers=headers, method="POST"), timeout=10):
                pass
        except (OSError, ValueError) as exc:
            if not self.failed:  # once: a phone without signal shouldn't fill the terminal
                print(f"Couldn't send the push notice to {self.url}: {exc}", file=sys.stderr)
            self.failed = True


def max_answering(given: int | None = None) -> int:
    """`--max-answering`, else "web_max_answering" in ~/.quark/config.json, else 3; 1 to 12."""
    value = given
    if value is None:
        saved = config.load_saved_config()
        value = saved.get("web_max_answering") if isinstance(saved, dict) else None
    if isinstance(value, bool) or not isinstance(value, int):
        return MAX_ANSWERING
    return max(1, min(MAX_ANSWERING_TOP, value))


NOTICE_LINKS = 500  # opaque ntfy links remembered (see WebServer.notice_link)


def notify_names() -> bool:
    """Whether ntfy notices name the folder and the task ("web_notify_names": true)."""
    saved = config.load_saved_config()
    return isinstance(saved, dict) and saved.get("web_notify_names") is True


def notice_language() -> str:
    """The language for ntfy notices: the one the web page last said it shows
    ("web_language" in ~/.quark/config.json), else the computer's own (LANG), else English."""
    saved = config.load_saved_config()
    chosen = saved.get("web_language") if isinstance(saved, dict) else None
    if chosen in LANGUAGES:
        return chosen
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        code = os.environ.get(name, "")[:2].lower()
        if code:
            return code if code in LANGUAGES else "en"
    return "en"


def remember_language(lang: str) -> bool:
    """Saves the page's language for the ntfy notices; False when it isn't one Quark speaks.
    Leaves a config file it can't read alone instead of writing over it."""
    if lang not in LANGUAGES:
        return False
    path = config.SAVED_CONFIG_PATH
    try:
        saved = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        return True
    if not isinstance(saved, dict) or saved.get("web_language") == lang:
        return True
    saved["web_language"] = lang
    path.parent.mkdir(parents=True, exist_ok=True)
    config.save_config(saved)
    return True


def notify_settings() -> tuple[str | None, str | None]:
    saved = config.load_saved_config()
    url = saved.get("web_notify") if isinstance(saved, dict) else None
    token = saved.get("web_notify_token") if isinstance(saved, dict) else None
    if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc:
        return None, None
    return url, token if isinstance(token, str) and token else None


def set_notify(value: str) -> str:
    """`quark web --notify new|URL|off`: saves where push notices go and says how to get them."""
    saved = config.load_saved_config()
    if value == "off":
        saved.pop("web_notify", None)
        saved.pop("web_notify_token", None)
        config.save_config(saved)
        return "Push notices are off."
    if value == "new":
        value = f"https://ntfy.sh/quark-{secrets.token_urlsafe(18).replace('_', 'x').replace('-', 'y')}"
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc or len(parts.path.strip("/")) < 1:
        raise ValueError("Give `new`, `off` or an ntfy topic URL such as https://ntfy.example.com/my-topic.")
    saved["web_notify"] = value
    config.save_config(saved)
    host = f"{parts.scheme}://{parts.netloc}"
    topic = parts.path.strip("/")
    return (
        f"Push notices go to {value}\n"
        f"On the phone: install the ntfy app (F-Droid or Google Play), tap +, and subscribe to the topic\n"
        f"  {topic}\n"
        + (f"with \"Use another server\" set to {host}.\n" if host != "https://ntfy.sh" else "")
        + "Keep the topic secret: anyone who knows it can read the notices (they never carry the "
        "conversation, only \"needs your OK\", \"finished\" or \"stopped\").\n"
        "Restart `quark web` for it to take effect."
    )


# ---------------------------------------------------------------------------- HTTP


def phone_url(proxy_hosts: frozenset[str]) -> str | None:
    """The address a phone reaches this at through the proxy: "web_url" in ~/.quark/config.json, or
    the one Telegram's /web uses. None without one, or if its name isn't one we answer to."""
    try:
        telegram = json.loads((config.CONFIG_DIR / "telegram.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        telegram = None
    for saved in (config.load_saved_config(), telegram):
        address = saved.get("web_url") if isinstance(saved, dict) else None
        if not address:
            continue
        try:
            base = urlsplit(str(address).strip())
            host, port = base.hostname, base.port  # either can raise on a malformed address
        except ValueError:
            return None
        if base.scheme not in ("http", "https") or not host or host not in proxy_hosts:
            return None
        return f"{base.scheme}://{host}{f':{port}' if port else ''}{base.path.rstrip('/')}/"
    return None


MAX_DOWNLOAD = 512 * 1024 * 1024  # the biggest file a page may download from its folder


class NotDownloadable(Exception):
    """Why a file can't be downloaded; `status` is the HTTP answer to give."""

    def __init__(self, message: str, status: int = 403):
        super().__init__(message)
        self.status = status


def download_target(workspace: str, path: str) -> Path:
    """The file `path` names (relative to `workspace`, or absolute inside it), for the page's
    Download button on a file Quark wrote. Only a regular file inside the conversation's own
    folder, symbolic links followed (one that leads out is refused), and nothing inside a .git
    folder (git's own files, its config among them, are not the project's documents)."""
    from .tools.fs import _is_dot_git  # lazy: the tools aren't needed to start `quark web`

    if not path or "\x00" in path:
        raise NotDownloadable("No file given.", 400)
    root = Path(workspace).resolve()
    candidate = Path(path).expanduser()
    candidate = candidate if candidate.is_absolute() else root / candidate
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        raise NotDownloadable("That file is no longer there.", 404) from None
    try:
        inside = resolved.relative_to(root)
    except ValueError:
        raise NotDownloadable("Only files inside this conversation's folder can be downloaded.") from None
    if any(_is_dot_git(part) for part in inside.parts):
        raise NotDownloadable("Files inside .git can't be downloaded.")
    if not resolved.is_file():
        raise NotDownloadable("That is not a file.", 404 if not resolved.exists() else 403)
    if resolved.stat().st_size > MAX_DOWNLOAD:
        raise NotDownloadable(f"That file is larger than {MAX_DOWNLOAD // (1024 * 1024)} MB.", 413)
    return resolved


MAX_OPEN_TEXT = 5 * 1024 * 1024  # a text file larger than this is only downloaded
# Opened in the browser as themselves. Never HTML or SVG (they would run scripts with the page's
# sign-in): those, like any other text, open as plain text.
OPEN_AS = {
    ".pdf": "application/pdf",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".webp": "image/webp", ".avif": "image/avif", ".bmp": "image/bmp",
    ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".wav": "audio/wav", ".m4a": "audio/mp4",
    ".mp4": "video/mp4", ".webm": "video/webm",
}


def open_type(target: Path) -> str | None:
    """How the browser may show `target` when the page's Open button asks (GET /api/file with
    open=1): a PDF, a picture, a sound or a video as itself, any text (Markdown, code, HTML,
    SVG…) as plain text, and None for anything else (it can only be downloaded)."""
    known = OPEN_AS.get(target.suffix.lower())
    if known:
        return known
    try:
        if target.stat().st_size > MAX_OPEN_TEXT:
            return None
        with target.open("rb") as handle:
            sample = handle.read(64 * 1024)
    except OSError:
        return None
    if b"\x00" in sample:
        return None
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError as exc:
        if exc.start < len(sample) - 4:  # not just a character cut at the end of the sample
            return None
    return "text/plain; charset=utf-8"


def attachment_header(name: str, inline: bool = False) -> str:
    """Content-Disposition for a download called `name`: an ASCII fallback, and the real name
    (accents, ñ) for every browser that reads `filename*`."""
    from urllib.parse import quote

    plain = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in name) or "file"
    return f"{'inline' if inline else 'attachment'}; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"


def _same_token(given: str, token: str) -> bool:
    """compare_digest of two texts, which raises on non-ASCII ones: compare their bytes."""
    return hmac.compare_digest(given.encode("utf-8", "replace"), token.encode("utf-8", "replace"))


class WebServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, args: argparse.Namespace, token: str | None, workspace: str):
        # Names a proxy in front of us is reached by, on whatever port the proxy listens.
        self.proxy_hosts = config.resolve_web_allow_hosts(getattr(args, "allow_host", None))
        super().__init__(address, Handler)
        self.token = token
        self.workspace = workspace
        self.cores = Cores(args)
        self.devices = Devices()
        self.pairing = Pairing()
        self._notice_links: dict[str, tuple[dict, float]] = {}  # ntfy's opaque links (notice_link)
        self._notice_lock = threading.Lock()
        self.static = StaticFiles()
        self.relay = None  # relay.ComputerLink when `quark web --relay` / "web_relay" is on
        self.max_answering = max_answering(getattr(args, "max_answering", None))
        self.push = webpush.WebPush() if token is not None and webpush.available() else None
        self.scheduler = Scheduler(self.cores)  # started by serve_web
        self.scheduler.default_workspace = workspace
        from .tasks import WebTasks

        self.tasks = WebTasks(self.cores, workspace)  # background Momentum tasks on their own branch
        self.updates = WebUpdates(busy=lambda: self.cores.state()["busy"], shutdown=self.shutdown)
        self.scheduler.paused = lambda: self.updates.locked  # no task or webhook starts mid-update
        url, notify_token = notify_settings()
        if token is not None and (url or self.push is not None):
            self.cores.notifier = Notifier(
                url, notify_token, self.notice_link, self.push, self.page_link, self.device_alive
            )
        host, port = self.server_address[:2]
        names = {"localhost", "127.0.0.1", "[::1]", str(host), getattr(args, "host", None) or ""}
        self.allowed_hosts = {f"{n}:{port}" for n in names if n} | {n for n in names if n}

    def notice_link(self, core: Core) -> str | None:
        """What an ntfy notice opens. On a public ntfy server anyone who knows the topic reads it,
        so by default it's an opaque address (`/?n=...`) that only a signed-in device turns into the
        conversation; with "web_notify_names" it's the full one, folder and conversation in sight."""
        if notify_names():
            return self.conversation_link(core)
        root = phone_url(self.proxy_hosts)
        if root is None or self.token is None:
            return None
        params = {"workspace": core.workspace}
        if core.session:
            params["session"] = core.session
        handle = secrets.token_urlsafe(12)
        now = time.time()
        with self._notice_lock:
            self._notice_links = {k: v for k, v in self._notice_links.items() if v[1] > now}
            while len(self._notice_links) >= NOTICE_LINKS:
                self._notice_links.pop(next(iter(self._notice_links)))
            self._notice_links[handle] = (params, now + LINK_LIFETIME)
        return f"{root}?{urlencode({'n': handle})}"

    def open_notice(self, handle: str) -> dict | None:
        with self._notice_lock:
            found = self._notice_links.get(handle)
        if found is None or found[1] < time.time():
            return None
        return found[0]

    def conversation_link(self, core: Core) -> str | None:
        """The address that opens this core's conversation on the phone, signed (see sign_link)."""
        root = phone_url(self.proxy_hosts)
        if root is None or self.token is None:
            return None
        params = {"workspace": core.workspace}
        if core.session:
            params["session"] = core.session
        return f"{root}?{urlencode(sign_link(self.token, params))}"

    def page_link(self, core: Core) -> str:
        """The same, as a path on this server: what a Web Push notice opens in the installed app."""
        if self.token is None:
            return "/"
        params = {"workspace": core.workspace}
        if core.session:
            params["session"] = core.session
        return f"/?{urlencode(sign_link(self.token, params))}"

    def device_alive(self, device: str) -> bool:
        """Whether the device that subscribed to Web Push is still signed in ("computer": yes)."""
        return device == "computer" or any(d.get("id") == device for d in self.devices.list())

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], ConnectionError):
            return  # a page closed or reloaded mid-request
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server: WebServer
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # quiet: the terminal is for the URL and errors
        pass

    # -- helpers

    def _reply(self, status: int, body: bytes = b"", content_type: str = "text/plain; charset=utf-8", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if "Cache-Control" not in (headers or {}):
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self._cors()
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _cors(self) -> None:
        """Development only (desktop/scripts/dev_bridge.py, no token): the Vite dev server's
        page lives on another port."""
        if self.server.token is None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "*")

    def _query(self) -> dict[str, str]:
        return {k: v[-1] for k, v in parse_qs(urlsplit(self.path).query).items()}

    @property
    def _via_relay(self) -> bool:
        """Came through the relay (quark/relay.py): from a phone's tunnel, never this computer."""
        return self.client_address == RELAY_PEER

    @property
    def _via_funnel(self) -> bool:
        """Came from the internet through `tailscale funnel`: Tailscale marks those requests
        (and removes the mark from any request that arrives with it already)."""
        return self.headers.get("Tailscale-Funnel-Request") is not None

    def _host_ok(self) -> bool:
        if self._via_funnel and not urlsplit(self.path).path.startswith("/api/hook/"):
            # Public through Funnel (on purpose, or because Funnel is on for the port that
            # `tailscale serve` uses): only a webhook, which has its own secret, is answered.
            return False
        host = (self.headers.get("Host") or "").lower()
        if self._via_relay:
            # The phone's browser opens its tunnel at 127.0.0.1 on a port of its own.
            return _LOOPBACK_HOST.fullmatch(host) is not None
        return host in self.server.allowed_hosts or self._is_proxy_host(host)

    def _is_proxy_host(self, host: str) -> bool:
        name, colon, port = host.partition(":")
        if colon and not (port.isascii() and port.isdigit()):
            return False
        return name in self.server.proxy_hosts

    def _cookie_name(self) -> str:
        """The cookie's name carries the port the browser used, so another service on the same
        name (cookies ignore ports) that sets or reads its own cookie doesn't clash with Quark's.
        It can't stop the browser from *sending* Quark's cookie to that service."""
        if self._via_relay:  # the tunnel's local port may change from one day to the next
            return f"{COOKIE}_relay"
        port = (self.headers.get("Host") or "").rpartition(":")[2]
        return f"{COOKIE}_{port}" if port.isascii() and port.isdigit() else COOKIE

    def _cookie(self, key: str | None = None) -> str:
        """The cookie that keeps this browser signed in: the computer's token, or a device key."""
        age = COOKIE_DAYS * 86400
        # Through an HTTPS proxy (tailscale serve) the browser never needs it over plain HTTP.
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else ""
        value = key or self.server.token
        return f"{self._cookie_name()}={value}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict{secure}"

    def _given_key(self) -> tuple[str, bool]:
        """The key this request carries, and whether it came as `Authorization: Bearer` (an app)
        rather than the cookie (a browser)."""
        auth = self.headers.get("Authorization") or ""
        if auth[:7].lower() == "bearer ":
            return auth[7:].strip(), True
        jar = cookies.SimpleCookie(self.headers.get("Cookie") or "")
        name = self._cookie_name()
        return (jar[name].value if name in jar else ""), False

    def _authorized(self) -> bool:
        """Whether the request carries the computer's token or the key of a device not revoked.
        Notes which (self.device: None for the computer's token) and the key (self.key)."""
        self.device: dict | None = None
        self.key: str | None = None
        self.bearer = False
        token = self.server.token
        if token is None:
            return True
        given, self.bearer = self._given_key()
        if _same_token(given, token):
            self.key = given
            return True
        device = self.server.devices.match(given) if given else None
        if device is not None:
            self.device, self.key = device, given
            return True
        return False

    def _still_authorized(self) -> bool:
        """For a long stream: the device it was opened with hasn't been revoked since."""
        return self.device is None or self.server.devices.match(self.key or "") is not None

    @property
    def _is_computer(self) -> bool:
        """Signed in with the computer's own token (not a device key): may manage devices."""
        return self.server.token is not None and self.key is not None and self.device is None

    def _on_this_computer(self) -> bool:
        """The page was opened here, at localhost, not through a proxy (which also connects from
        this computer, but with its own Host and forwarding headers)."""
        host = (self.headers.get("Host") or "").lower()
        port = self.server.server_address[1]
        forwarded = any(h.lower().startswith(("x-forwarded-", "forwarded", "tailscale-")) for h in self.headers)
        near = self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
        return near and not forwarded and host in (f"localhost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}")

    def _phone_url(self) -> str | None:
        """Where to send a phone, or None. Never for a page that isn't on this computer: the link
        made with it carries the access token."""
        if self.server.token is None or not self._on_this_computer() or self.device is not None:
            return None
        address = phone_url(self.server.proxy_hosts)
        if address is None and self.server.relay is not None:
            return RELAY_LINK  # the QR carries the relay's link instead (see /api/phone)
        return address

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin or self.server.token is None:
            return True
        netloc = urlsplit(origin).netloc.lower()
        if self._via_relay:
            return netloc == (self.headers.get("Host") or "").lower()
        if netloc in self.server.allowed_hosts:
            return True
        # Behind a proxy the port counts too: another service on the same machine (same name,
        # other port) is another site, and cookies alone wouldn't tell them apart.
        return self._is_proxy_host(netloc) and netloc == (self.headers.get("Host") or "").lower()

    def _body(self, limit: int = MAX_BODY) -> str:
        """Reads the whole request body. Every POST reads it before answering, even a refusal:
        a body left unread would be taken for the next request on the kept-alive connection
        (which then fails with 501 "Unsupported method ('{...}POST')"). Over `limit`, nothing is
        read and the connection is closed instead."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > limit:
            self.close_connection = True
            raise ValueError("Request too large.")
        self._raw_body = self.rfile.read(length)
        return self._raw_body.decode("utf-8", errors="replace")

    # -- verbs

    def do_GET(self):
        if not self._host_ok():
            return self._reply(403, b"Unknown host.")
        url = urlsplit(self.path)
        query = self._query()
        given = query.get("token")
        if given is not None and self.server.token is not None:
            if not _same_token(given, self.server.token):
                return self._reply(403, b"Wrong token. Use the URL `quark web` printed.")
            rest = {k: v for k, v in query.items() if k != "token"}
            if rest:  # opened from another app, this redirect may arrive without the new cookie
                rest = sign_link(self.server.token, rest)
            location = url.path + ("?" + urlencode(rest) if rest else "")
            return self._reply(303, b"", headers={"Set-Cookie": self._cookie(), "Location": location or "/"})
        if url.path == "/" and "pair" in query and self.server.token is not None:
            return self._reply(200, *pair_page(query["pair"]))
        if url.path in PUBLIC_FILES or (url.path.startswith(PUBLIC_DIRS) and ".." not in url.path and "\\" not in url.path):
            return self._static(url.path)
        if not self._authorized():
            if url.path == "/":
                if not query or "n" in query or link_is_signed(self.server.token, query):
                    return self._reply(401, RETRY_PAGE, "text/html; charset=utf-8", NO_FRAMES)
                return self._reply(401, confirm_page(query), "text/html; charset=utf-8", NO_FRAMES)
            return self._reply(401, NO_ACCESS.encode("utf-8"))
        if url.path == "/" and "n" in query:  # tapped an ntfy notice: open its conversation
            params = self.server.open_notice(query["n"])
            location = "/?" + urlencode(sign_link(self.server.token, params)) if params and self.server.token else "/"
            return self._reply(303, b"", headers={"Location": location})
        if url.path == "/api/events":
            return self._events(query.get("client", ""))
        if url.path == "/api/state":  # asked by Telegram's /weboff before turning this off
            state = {**self.server.cores.state(), "api": API_VERSION, "version": __version__}
            return self._json(200, state)
        if url.path == "/api/cores":
            return self._json(200, {"cores": self.server.cores.describe()})
        if url.path == "/api/devices":
            if not self._is_computer:
                return self._reply(403, b"Only from a browser signed in with the computer's own token.")
            return self._json(200, {"devices": self.server.devices.list()})
        if url.path == "/api/push":  # Web Push: whether it can be turned on, and with what key
            push = self.server.push
            answer = {"available": push is not None, "key": push.public_key() if push else None}
            if push is None:
                answer["hint"] = webpush.INSTALL_HINT if self.server.token is not None and not webpush.available() else None
            elif query.get("endpoint"):
                answer["subscribed"] = push.has(query["endpoint"])
            return self._json(200, answer)
        if url.path == "/api/schedules":
            return self._json(200, self.server.scheduler.listing())
        if url.path == "/api/tasks":
            return self._json(200, self.server.tasks.listing())
        if url.path == "/api/tasks/diff":
            return self._json(*self.server.tasks.diff(query.get("name", "")))
        if url.path == "/api/file":  # a file Quark wrote, from the conversation's folder
            return self._download(query)
        if url.path == "/api/me":
            # "name": what the phone app calls this computer, instead of an address.
            return self._json(200, {"device": self.device, "computer": self._is_computer, "name": computer_name()})
        if url.path == "/api/update":  # is a newer Quark out, and how far an update has got
            return self._json(200, self.server.updates.status(force=query.get("check") == "1"))
        return self._static(url.path)

    def _download(self, query: dict[str, str]) -> None:
        """GET /api/file?client=…&path=…: the file, as a download, from the folder of that page's
        core. `check=1` answers {name, size} instead, so the page can say why before leaving."""
        core = self.server.cores.get(query.get("client", ""))
        if core is None:
            return self._reply(409, b"No core for this page; start one first.")
        try:
            target = download_target(core.workspace, query.get("path", ""))
        except NotDownloadable as exc:
            return self._reply(exc.status, str(exc).encode("utf-8"))
        size = target.stat().st_size
        shown = open_type(target) if query.get("open") == "1" or query.get("check") == "1" else None
        if query.get("check") == "1":
            return self._json(200, {"name": target.name, "size": size, "opens": shown is not None})
        if query.get("open") == "1" and shown is None:
            return self._reply(415, b"This file can't be shown in the browser: download it instead.")
        try:
            handle = target.open("rb")
        except OSError as exc:
            return self._reply(403, f"Can't read that file: {exc.strerror or exc}".encode("utf-8"))
        with handle:
            self.send_response(200)
            # Never shown as a page of this site (an .html or .svg Quark wrote could run scripts
            # with the page's sign-in): always a download, of no type the browser would open.
            # Open: only the types open_type() allows, as themselves (a PDF keeps the browser's
            # viewer, which a sandbox would turn off; it runs no script of the page's origin).
            self.send_header("Content-Type", shown or "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", attachment_header(target.name, inline=shown is not None))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if shown != "application/pdf":
                self.send_header("Content-Security-Policy", "sandbox; default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'")
            self.send_header("Referrer-Policy", "no-referrer")
            self._cors()
            self.end_headers()
            if self.command == "HEAD":
                return
            while chunk := handle.read(256 * 1024):
                self.wfile.write(chunk)

    def _json(self, status: int, data) -> None:
        self._reply(status, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

    def do_OPTIONS(self):
        if self.server.token is not None:
            return self._reply(405, b"Not allowed.")
        self._reply(204)

    def do_HEAD(self):
        if urlsplit(self.path).path == "/api/events":  # a stream has no headers-only answer
            return self._reply(405, headers={"Allow": "GET"})
        self.do_GET()

    def do_POST(self):
        # Only the headers decide how much is read: a large body only from a signed-in client.
        allowed = self._host_ok() and self._same_origin()
        try:
            body = self._body(MAX_BODY if allowed and self._authorized() else PUBLIC_BODY)
        except ValueError as exc:
            return self._reply(413, str(exc).encode("utf-8"))
        if not allowed:
            return self._reply(403, b"Forbidden.")
        if urlsplit(self.path).path == "/api/pair":
            return self._pair(body)
        if urlsplit(self.path).path.startswith("/api/hook/"):  # its own secret, not a sign-in
            hook_id = urlsplit(self.path).path[len("/api/hook/"):]
            return self._json(*self.server.scheduler.webhook(hook_id, self.headers, self._raw_body))
        if not self._authorized():
            return self._reply(
                401,
                b"Quark's access token changed (was `quark web` restarted?). "
                b"Open the URL it printed in the terminal again.",
            )
        path = urlsplit(self.path).path
        if path.startswith("/api/schedules/"):
            return self._json(*self.server.scheduler.api(path, body))
        if path.startswith("/api/tasks/"):
            if self.server.updates.locked and path in ("/api/tasks/start", "/api/tasks/resume"):
                return self._reply(503, b"Quark is updating and restarts in a moment.")
            return self._json(*self.server.tasks.api(path, body))
        if path == "/api/update":
            return self._update(body)
        if self.server.updates.locked and path in ("/api/start", "/api/send"):
            return self._reply(503, b"Quark is updating and restarts in a moment.")
        if path == "/api/phone":  # the QR of "Open on your phone"
            address = self._phone_url() if self._is_computer else None
            if address is None:
                return self._reply(403, b"Only from this computer, and with the web's address set.")
            code = self.server.pairing.new()
            relay = self.server.relay.link(code) if self.server.relay is not None else None
            direct = None if address == RELAY_LINK else f"{address}?{urlencode({'pair': code})}"
            # "url" is what the QR carries: with the relay on, the relay's link, which reaches the
            # computer from anywhere (the Tailscale address only with Tailscale on in the phone).
            # "direct", when there is one, is for the browser or a phone that has Tailscale.
            link = {"url": relay or direct, "relay": relay, "direct": direct, "days": COOKIE_DAYS, "minutes": PAIR_MINUTES}
            return self._json(200, link)
        if path == "/api/answer":
            return self._answer(body)
        if path == "/api/language":  # the page's language, for the ntfy notices
            try:
                lang = json.loads(body or "{}").get("lang")
            except (ValueError, AttributeError):
                lang = None
            if not isinstance(lang, str) or not remember_language(lang):
                return self._reply(400, b"The request body must be an object with lang: en, es or ca.")
            return self._json(200, {"lang": lang})
        if path in ("/api/push/subscribe", "/api/push/unsubscribe"):
            return self._push(path, body)
        if path == "/api/devices/revoke":
            try:
                wanted = json.loads(body or "{}").get("id")
            except (ValueError, AttributeError):
                wanted = None
            if not isinstance(wanted, str) or not wanted:
                return self._reply(400, b"The request body must be an object with the device's id.")
            # A device may give back its own key (the phone app's Forget); only the computer
            # takes back others.
            own = self.device.get("id") if isinstance(self.device, dict) else None
            if not self._is_computer and (own is None or wanted != own):
                return self._reply(403, b"Only from a browser signed in with the computer's own token.")
            return self._json(200, {"revoked": self.server.devices.revoke(wanted)})
        if path == "/api/transcribe":  # a voice note recorded on the page (see voice.py)
            from . import voice

            try:
                heard = voice.transcribe_upload(body)
            except voice.VoiceError as exc:
                return self._reply(422, str(exc).encode("utf-8"))
            return self._reply(200, json.dumps(heard).encode("utf-8"), "application/json; charset=utf-8")
        if path == "/api/speak":  # Quark's answer read aloud, in the spoken conversation (speech.py)
            from . import speech
            from .voice import VoiceError

            try:
                spoken = speech.speak_request(body)
            except VoiceError as exc:
                return self._reply(422, str(exc).encode("utf-8"))
            return self._reply(200, spoken.audio, spoken.mime, {"Cache-Control": "no-store"})
        client = self._query().get("client", "")
        if not client:
            return self._reply(400, b"Missing client id.")
        try:
            if path == "/api/start":
                options = json.loads(body or "{}")
                if not isinstance(options, dict) or not isinstance(options.get("workspace", ""), (str, type(None))):
                    raise ValueError("The request body must be an object with a text workspace.")
                workspace = (options.get("workspace") or "").strip() or self.server.workspace
                self.server.cores.start(client, workspace, options.get("session"), options.get("fresh") is True)
            elif path == "/api/attach":
                options = json.loads(body or "{}")
                core_id = options.get("core") if isinstance(options, dict) else None
                if not isinstance(core_id, str) or not core_id:
                    raise ValueError("The request body must be an object with the core to attach to.")
                try:
                    attached = self.server.cores.attach(client, core_id)
                except LookupError as exc:
                    return self._reply(410, str(exc).encode("utf-8"))
                return self._reply(200, json.dumps(attached).encode("utf-8"), "application/json; charset=utf-8")
            elif path == "/api/send":
                core = self.server.cores.get(client)
                if core is None:
                    return self._reply(409, b"No core for this page; start one first.")
                core.send(client, body)
            elif path == "/api/stop":
                self.server.cores.detach(client, force=self._query().get("force") == "1")
            elif path == "/api/visible":  # the page is on screen or not: push notices only when not
                options = json.loads(body or "{}")
                if not isinstance(options, dict) or not isinstance(options.get("visible"), bool):
                    raise ValueError("The request body must be an object with visible: true or false.")
                with self.server.cores.lock:
                    self.server.cores.visible[client] = options["visible"]
                core = self.server.cores.get(client)
                if core is not None and not options["visible"]:
                    self.server.cores.left(core)
            else:
                return self._reply(404, b"Not found.")
        except (ValueError, OSError) as exc:
            return self._reply(400, str(exc).encode("utf-8"))
        self._reply(204)

    # -- endpoints

    def _answer(self, body: str) -> None:
        """Denies a permission from outside any page: the Deny button of a phone notice.
        {"core", "approval", "approved": false, "note"?}. Only refusing: allowing needs the
        conversation on screen (and, in the Android app, the fingerprint if it's turned on)."""
        try:
            options = json.loads(body or "{}")
        except ValueError:
            options = None
        if not isinstance(options, dict) or not isinstance(options.get("core"), str) or not isinstance(options.get("approval"), str):
            return self._reply(400, b"The request body must be an object with the core and the approval.")
        if options.get("approved") is not False:
            return self._reply(400, b"Only denying is possible here: open the conversation to allow.")
        note = options.get("note")
        if note is not None and not isinstance(note, str):
            return self._reply(400, b"The note must be text.")
        with self.server.cores.lock:
            core = self.server.cores.cores.get(options["core"])
        if core is None or core.process.poll() is not None:
            return self._reply(410, b"That conversation is no longer running.")
        if options["approval"] not in core._approvals:
            return self._reply(409, b"That permission was already answered.")
        params = {"id": options["approval"], "approved": False}
        if note and note.strip():
            params["note"] = note.strip()[:2000]
        core.send(NOTICE_CLIENT, json.dumps({"id": secrets.token_hex(8), "method": "approve", "params": params}))
        return self._json(200, {"denied": True})

    def _push(self, path: str, body: str) -> None:
        """Turns Web Push on (the page's PushSubscription) or off (its endpoint) for this browser."""
        push = self.server.push
        if push is None:
            return self._reply(404, webpush.INSTALL_HINT.encode("utf-8"))
        try:
            options = json.loads(body or "{}")
        except ValueError:
            options = None
        if not isinstance(options, dict):
            return self._reply(400, b"The request body must be a JSON object.")
        if path.endswith("/unsubscribe"):
            endpoint = options.get("endpoint")
            if not isinstance(endpoint, str):
                return self._reply(400, b"The request body must have the subscription's endpoint.")
            return self._json(200, {"removed": push.unsubscribe(endpoint)})
        sub = webpush.valid_subscription(options.get("subscription"))
        if sub is None:
            return self._reply(400, b"Not a push subscription (endpoint and keys p256dh, auth).")
        push.subscribe(sub, self.device["id"] if self.device else "computer")
        if self.server.cores.notifier is None:  # the first one: notices start without a restart
            self.server.cores.notifier = Notifier(
                None, None, self.server.notice_link, push, self.server.page_link, self.server.device_alive
            )
        return self._json(200, {"subscribed": True})

    def _update(self, body: str) -> None:
        """{"action": "install"}: update when no task is running, then restart; "cancel" while waiting."""
        try:
            action = json.loads(body or "{}").get("action")
        except (ValueError, AttributeError):
            action = None
        try:
            if action == "install":
                return self._json(200, self.server.updates.start())
            if action == "cancel":
                return self._json(200, self.server.updates.cancel())
        except ValueError as exc:
            return self._reply(409, str(exc).encode("utf-8"))
        self._reply(400, b'The request body must be {"action": "install"} or {"action": "cancel"}.')

    def _pair(self, body: str) -> None:
        """A pairing code (from the QR) for a device key of its own. A browser gets it as its
        cookie (the page never sees it); an app asks for it with "key": true and keeps it."""
        if self.server.token is None:
            return self._reply(404, b"Not found.")
        try:
            options = json.loads(body or "{}")
        except ValueError:
            options = None
        if not isinstance(options, dict) or not isinstance(options.get("code"), str):
            return self._reply(400, b"The request body must be an object with the pairing code.")
        if not self.server.pairing.use(options["code"]):
            return self._reply(403, PAIR_USED.encode("utf-8"))
        name = options.get("name") if isinstance(options.get("name"), str) and options.get("name").strip() else None
        device, key = self.server.devices.add(name.strip() if name else device_name(self.headers.get("User-Agent") or ""))
        answer = {"device": device}
        if options.get("key") is True:
            answer["key"] = key
        body = json.dumps(answer).encode("utf-8")
        self._reply(200, body, "application/json; charset=utf-8", {"Set-Cookie": self._cookie(key)})

    def _static(self, path: str) -> None:
        if path in ("", "/"):
            path = "/index.html"
        root = STATIC_DIR.resolve()
        target = (root / path.lstrip("/")).resolve()
        if root not in target.parents or not target.is_file():
            if not (root / "index.html").is_file():
                return self._reply(500, b"The web UI isn't built: run `npm run build:web` in desktop/.")
            return self._reply(404, b"Not found.")
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "image/svg+xml"):
            content_type += "; charset=utf-8"
        if target.name == "index.html":
            return self._app_page(target.read_bytes(), content_type)
        body, etag, packed = self.server.static.get(target)
        # Asked again each time (the files keep their names from one build to the next), answered
        # with 304 while unchanged.
        headers = {"Cache-Control": "no-cache", "ETag": etag, "Vary": "Accept-Encoding"}
        if target.name == "sw.js":
            headers["Service-Worker-Allowed"] = "/"
        if target.name == PANEL_FRAME:
            headers["Content-Security-Policy"] = PANEL_CSP
        if etag in (self.headers.get("If-None-Match") or ""):
            return self._reply(304, b"", content_type, headers)
        if packed is not None and accepts_gzip(self.headers.get("Accept-Encoding")):
            headers["Content-Encoding"] = "gzip"
            body = packed
        self._reply(200, body, content_type, headers)

    def _app_page(self, body: bytes, content_type: str) -> None:
        """index.html, with what this server adds: the boot data (in a script with a fresh nonce,
        the only inline one the CSP lets run), the app's manifest and icons, and the cookie."""
        headers = {}
        if self.server.token is not None and not self.bearer:  # each visit starts the cookie's days again
            headers["Set-Cookie"] = self._cookie(self.key)
        boot = {
            "workspace": self.server.workspace,
            "computer": computer_name(),  # the header says where you are
            "version": __version__,
            "phone": self._phone_url() is not None,
            "maxAnswering": self.server.max_answering,
            "voice": voice_ready(),
            "speech": speech_where(),
        }
        boot = json.dumps(boot)
        nonce = secrets.token_urlsafe(16)
        script = f'<script nonce="{nonce}">window.__QUARK_WEB__ = {boot.replace("<", chr(92) + "u003c")};</script>'
        body = body.replace(b"<head>", b"<head>" + script.encode("utf-8") + APP_HEAD.encode("utf-8"), 1)
        headers["Content-Security-Policy"] = app_csp(nonce)
        headers["X-Frame-Options"] = "DENY"
        if accepts_gzip(self.headers.get("Accept-Encoding")):
            headers["Content-Encoding"] = "gzip"
            headers["Vary"] = "Accept-Encoding"
            body = gzip_bytes(body)
        self._reply(200, body, content_type, headers)

    def _events(self, client: str) -> None:
        """The page's core's output as Server-Sent Events, each with its number as `id`. A page
        that reconnects (`Last-Event-ID`, which EventSource sends by itself, or `?since=`) gets
        what it missed; if that's no longer kept, a `resync` event asks it to reload the history."""
        core = self.server.cores.get(client)
        if core is None:
            return self._reply(404, b"No core for this page.")
        query = self._query()
        # The page that started the core, on its first stream, gets it from its first event: one
        # that connects late (Android's WebView while the screen is being remade) would otherwise
        # miss "ready" and stay on "Starting Quark…" (pages before 0.17.8 don't ask for since=0).
        start = 0 if core.starter == client else core.resume_from
        core.starter = None
        try:
            after = int(self.headers.get("Last-Event-ID") or query.get("since") or start)
        except ValueError:
            after = start
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        # Compressed as it goes (each batch flushed whole): streamed text is mostly JSON around a
        # few words, so a long answer takes several times fewer bytes.
        packer = None
        if accepts_gzip(self.headers.get("Accept-Encoding")):
            packer = zlib.compressobj(6, zlib.DEFLATED, 31)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self._cors()
        self.end_headers()
        self.close_connection = True

        def send(chunk: bytes) -> None:
            if packer is not None:
                chunk = packer.compress(chunk) + packer.flush(zlib.Z_SYNC_FLUSH)
            self.wfile.write(chunk)
            self.wfile.flush()

        core.listening += 1
        core.streaming[client] = core.streaming.get(client, 0) + 1
        quiet_since = time.monotonic()
        try:
            # Wakes up every second at least, so a device revoked meanwhile (here or with
            # `quark web --revoke`) is cut off within about a second.
            while self.server.cores.get(client) is core and self._still_authorized():
                found, lost = core.entries(client, after, min(HEARTBEAT, REVOKE_CHECK))
                out = []
                if lost:
                    out.append(b"event: line\ndata: " + _event_line("resync").encode("utf-8") + b"\n\n")
                    if not found:
                        after = core.seq
                if not found and not lost:
                    if time.monotonic() - quiet_since >= HEARTBEAT:
                        send(b": keep-alive\n\n")
                        quiet_since = time.monotonic()
                    continue
                quiet_since = time.monotonic()
                ended = False
                for seq, kind, data in found:
                    out.append(f"id: {seq}\nevent: {kind}\ndata: {data}\n\n".encode("utf-8"))
                    after = seq
                    ended = ended or kind == "exit"
                send(b"".join(out))
                if ended:
                    break
        except OSError:
            pass  # the page went away; what it missed stays in the log for when it comes back
        finally:
            core.listening -= 1
            core.streaming[client] = core.streaming.get(client, 1) - 1
            if core.streaming[client] <= 0:
                core.streaming.pop(client, None)
            core.last_seen = core.client_seen[client] = time.monotonic()
            self.server.cores.left(core)


# ---------------------------------------------------------------------------- entry point


def _saved_token(new: bool = False) -> str:
    """The access token, kept in ~/.quark/web-token so a restarted `quark web` still accepts the
    cookie an open tab already has (no new URL to copy each time). `new` (--new-token) replaces
    it, which signs out every browser that had the old one."""
    path = config.CONFIG_DIR / "web-token"
    if not new:
        try:
            token = path.read_text(encoding="utf-8").strip()
            if len(token) >= 32:
                return token
        except OSError:
            pass
    token = secrets.token_urlsafe(24)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token + "\n")
    except OSError:
        pass  # still works, just with a new token next time
    return token


def _exit_when_idle(server: WebServer, minutes: float, check_every: float = 5.0) -> None:
    """--idle-exit: stops the server after that long without a single page open. A closed page's
    core goes away by itself (see Cores._reap), so "no cores" is "nobody is using this"."""
    last_used = time.monotonic()
    while True:
        time.sleep(check_every)
        if server.cores.state()["pages"]:
            last_used = time.monotonic()
        elif time.monotonic() - last_used >= minutes * 60:
            print(f"No page open for {minutes:g} min: stopping (--idle-exit).", file=sys.stderr)
            server.shutdown()
            return


def print_pairing_link(port: int) -> int:
    """`quark web --pair`: asks the `quark web` running here for a pairing link (what the QR of
    "Open on your phone" carries) and prints it, for a script that shows it as a QR."""
    token = read_token()
    if token is None:
        print("Error: `quark web` hasn't made its access token yet: start it first.", file=sys.stderr)
        return 1
    request = Request(
        f"http://127.0.0.1:{port}/api/phone?client=cli", data=b"", method="POST",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urlopen(request, timeout=5) as res:
            link = json.loads(res.read())
    except HTTPError as exc:
        print(f"Error: {exc.read().decode('utf-8', 'replace') or exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"Error: no `quark web` answering on port {port} ({exc}).", file=sys.stderr)
        return 1
    # Links on stdout, one per line, in the order scripts read them: the direct one first, then
    # the relay's (android/scripts/e2e.sh); what each is goes to stderr, for a person.
    relay, direct = link.get("relay"), link.get("direct")
    if direct:
        print(f"Through {urlsplit(direct).hostname}, with the app or the browser (needs Tailscale on in the phone):", file=sys.stderr)
        _print_link(direct)
    if relay:
        print("Through the relay, with the Quark app (no Tailscale needed):", file=sys.stderr)
        _print_link(relay)
    if not (relay or direct):
        _print_link(link["url"])
    if relay and direct:
        print("The same code is in both links: it works once, through either.", file=sys.stderr)
    print(f"Works once, for {link['minutes']} minutes.", file=sys.stderr)
    print_qr(link["url"], title="The QR below is the relay's link:" if relay and direct else None)
    return 0


def _print_link(link: str) -> None:
    """One link on stdout, in step with the lines on stderr around it; a reader that stopped
    (`| head -1`) is no error."""
    try:
        print(link, flush=True)
    except BrokenPipeError:
        sys.stdout = open(os.devnull, "w")  # nothing more reaches it, not even at exit


def print_qr(text: str, out=None, title: str | None = None) -> bool:
    """The link as a QR in the terminal (stderr), for a server with no screen of its own: scan
    it from `ssh` or `docker compose exec`. Only on a terminal, and only with the optional
    `segno` package (`quark-ai[relay]` and `[server]`, in the Docker image); otherwise the link
    and what to install."""
    out = out or sys.stderr
    if not (hasattr(out, "isatty") and out.isatty()):
        return False
    try:
        import segno
    except ImportError:
        print(
            "To see it here as a QR, install segno: `pipx inject quark-ai segno` "
            '(or `pip install "quark-ai[relay]"`).',
            file=out,
        )
        return False
    try:
        if title:
            print(title, file=out)
        segno.make(text, error="m").terminal(out=out, compact=True)
        out.flush()
    except (OSError, ValueError):
        return False
    return True


def _start_relay(server: WebServer, args: argparse.Namespace) -> bool:
    """`--relay URL` / "web_relay": also wait for phones on that relay (quark/relay.py)."""
    from . import relay

    try:
        url = relay.configured_url(getattr(args, "relay", None))
    except relay.RelayError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return False
    if url is None:
        return True
    if not relay.available():
        print(f"Error: {relay.INSTALL_HINT}", file=sys.stderr)
        return False
    if server.token is None:
        return True
    server.relay = relay.ComputerLink(url, server.process_request)
    server.relay.start()
    print(f"Relay: {url} (end-to-end encrypted; pin {server.relay.identity.pin[:12]}…). "
          "Pair a phone with `quark web --pair` or \"Open on your phone\".", file=sys.stderr)
    if not relay.wait_online(server.relay, 5):
        print(f"Relay: not reachable yet ({server.relay.error or 'connecting'}); retrying in the background.", file=sys.stderr)
    return True


def serve_web(args: argparse.Namespace) -> int:
    if getattr(args, "devices", False) or getattr(args, "revoke", None):
        devices = Devices()
        if args.revoke:
            gone = devices.revoke(args.revoke)
            if not gone:
                print(f"No device with id {args.revoke}.", file=sys.stderr)
                print(describe(devices.list()))
                return 1
            print("Revoked: " + ", ".join(f"{d['id']} ({d['name']})" for d in gone) + ". It's signed out at once.")
            return 0
        print(describe(devices.list()))
        return 0
    if getattr(args, "pair", False):
        return print_pairing_link(getattr(args, "port", None) or 8765)
    if getattr(args, "notify", None):
        try:
            print(set_notify(args.notify))
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        return 0
    if not (STATIC_DIR / "index.html").is_file():
        print("Error: the web UI isn't built (quark/web_ui/index.html is missing).", file=sys.stderr)
        return 1
    host = getattr(args, "host", None) or "127.0.0.1"
    port = getattr(args, "port", None) or 8765
    workspace = str(Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve())
    token = _saved_token(new=bool(getattr(args, "new_token", False)))
    try:
        server = WebServer((host, port), args, token, workspace)
    except OSError as exc:
        print(f"Error: can't listen on {host}:{port} ({exc}). Try another --port.", file=sys.stderr)
        return 1
    shown = "localhost" if host in ("127.0.0.1", "::1") else host
    url = f"http://{shown}:{server.server_address[1]}/?token={token}"
    print(f"Quark {__version__} web UI for {workspace}", file=sys.stderr)
    print(f"Open in your browser:  {url}", file=sys.stderr)
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("Warning: listening beyond this computer. Anyone with the URL can run the agent.", file=sys.stderr)
    print("Press Ctrl+C to stop.", file=sys.stderr)
    sys.stderr.flush()
    if getattr(args, "new_token", False):
        Devices().revoke("all")
        print("New access token: browsers and phones signed in before need this URL (or the QR) again.", file=sys.stderr)
    if server.cores.notifier is not None and server.cores.notifier.url:
        print(f"Push notices: {server.cores.notifier.url}", file=sys.stderr)
    if not _start_relay(server, args):
        server.server_close()
        return 1
    server.scheduler.start()
    if getattr(args, "open", False):
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    idle = getattr(args, "idle_exit", None) or 0
    if idle > 0:
        threading.Thread(target=_exit_when_idle, args=(server, idle), daemon=True).start()
    check_for_updates()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if server.relay is not None:
            server.relay.stop()
        server.cores.stop_all()
        server.server_close()
    if server.updates.restart:
        restart_after_update()
    return 0
