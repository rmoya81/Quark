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
browser. Requests whose Host header isn't the address we serve on are refused (DNS rebinding);
--allow-host / "web_allow_hosts" add exact names for a trusted proxy such as `tailscale serve`.

Standard library only.
"""

from __future__ import annotations

import argparse
import hmac
import json
import mimetypes
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from . import __version__, config

STATIC_DIR = Path(__file__).with_name("web_ui")
CHILD_ENV = "QUARK_WEB_CORE_ARGS"  # set on the child: run `serve` with these parsed options
COOKIE = "quark_web_token"
NO_ACCESS = "Open the URL that `quark web` printed in the terminal (it carries the access token)."
# A page opened from another app (a QR code, a chat) arrives without the Strict cookie even when the
# browser has it. Asking again from a page of our own sends it; without one, this says what to do.
RETRY_PAGE = f"""<!doctype html><html><head><meta charset="utf-8"><title>Quark</title>
<meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="font: 16px/1.5 system-ui; margin: 2rem"><p id="m" hidden>{NO_ACCESS}</p><noscript>{NO_ACCESS}</noscript>
<script>
let last = 0;
try {{ last = +sessionStorage.quarkRetry || 0; sessionStorage.quarkRetry = Date.now(); }} catch {{ last = Infinity; }}
if (Date.now() - last > 5000) location.replace(location.href);
else document.getElementById("m").hidden = false;
</script></body></html>""".encode("utf-8")
HEARTBEAT = 15.0  # seconds between SSE keep-alive comments
ORPHAN_GRACE = 20.0  # a core whose page went away is stopped after this many seconds
MAX_BODY = 64 * 1024 * 1024  # pasted images travel inside `send` requests


# ---------------------------------------------------------------------------- the child core


def child_args() -> argparse.Namespace | None:
    """The options a core started by `quark web` should serve with, or None if this isn't one."""
    raw = os.environ.pop(CHILD_ENV, None)  # so the agent's own shell commands don't inherit it
    if not raw:
        return None
    return argparse.Namespace(**json.loads(raw))


def core_command() -> list[str]:
    """How to start Quark again: the frozen executable itself, or this Python with `-m quark`."""
    custom = os.environ.get("QUARK_CORE_COMMAND")  # development: e.g. "/path/python -m quark"
    if custom:
        return custom.split()
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-m", "quark"]


def _forwarded_args(args: argparse.Namespace, workspace: str) -> str:
    options = {k: v for k, v in vars(args).items() if _jsonable(v)}
    for key in ("host", "port", "open", "web"):
        options.pop(key, None)
    options["command"] = "serve"
    options["workspace"] = workspace
    return json.dumps(options)


def _jsonable(value) -> bool:
    try:
        json.dumps(value)
        return True
    except (TypeError, ValueError):
        return False


class Core:
    """One `quark serve` process and the lines it has written that no page has read yet."""

    def __init__(self, args: argparse.Namespace, workspace: str):
        env = dict(os.environ)
        env[CHILD_ENV] = _forwarded_args(args, workspace)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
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
        self.lines: queue.Queue[tuple[str, str]] = queue.Queue()
        self.write_lock = threading.Lock()
        self.last_seen = time.monotonic()
        self.listening = 0
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        for line in self.process.stdout:
            self.lines.put(("line", line.rstrip("\n")))
        self.process.wait()
        self.lines.put(("exit", json.dumps({"code": self.process.returncode})))

    def send(self, line: str) -> None:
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
    """The cores of every open page, keyed by the client id each page picks for itself."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.cores: dict[str, Core] = {}
        self.lock = threading.Lock()
        threading.Thread(target=self._reap, daemon=True).start()

    def start(self, client: str, workspace: str) -> None:
        path = Path(workspace).expanduser()
        if not path.is_dir():
            raise ValueError(f"Not a folder: {workspace}")
        core = Core(self.args, str(path.resolve()))
        with self.lock:
            old, self.cores[client] = self.cores.get(client), core
        if old:
            old.stop()

    def get(self, client: str) -> Core | None:
        with self.lock:
            return self.cores.get(client)

    def stop(self, client: str) -> None:
        with self.lock:
            core = self.cores.pop(client, None)
        if core:
            core.stop()

    def stop_all(self) -> None:
        with self.lock:
            cores, self.cores = list(self.cores.values()), {}
        for core in cores:
            core.stop()

    def _reap(self) -> None:
        """Stops the cores of pages that were closed (no event stream for a while)."""
        while True:
            time.sleep(5)
            now = time.monotonic()
            with self.lock:
                gone = [
                    c for c, core in self.cores.items()
                    if core.listening == 0 and now - core.last_seen > ORPHAN_GRACE
                ]
            for client in gone:
                self.stop(client)


# ---------------------------------------------------------------------------- HTTP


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
        host, port = self.server_address[:2]
        names = {"localhost", "127.0.0.1", "[::1]", str(host), getattr(args, "host", None) or ""}
        self.allowed_hosts = {f"{n}:{port}" for n in names if n} | {n for n in names if n}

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

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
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
        port = (self.headers.get("Host") or "").rpartition(":")[2]
        return f"{COOKIE}_{port}" if port.isascii() and port.isdigit() else COOKIE

    def _authorized(self) -> bool:
        token = self.server.token
        if token is None:
            return True
        jar = cookies.SimpleCookie(self.headers.get("Cookie") or "")
        name = self._cookie_name()
        given = jar[name].value if name in jar else ""
        return _same_token(given, token)

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin or self.server.token is None:
            return True
        netloc = urlsplit(origin).netloc.lower()
        if netloc in self.server.allowed_hosts:
            return True
        # Behind a proxy the port counts too: another service on the same machine (same name,
        # other port) is another site, and cookies alone wouldn't tell them apart.
        return self._is_proxy_host(netloc) and netloc == (self.headers.get("Host") or "").lower()

    def _body(self) -> str:
        """Reads the whole request body. Every POST reads it before answering, even a refusal:
        a body left unread would be taken for the next request on the kept-alive connection
        (which then fails with 501 "Unsupported method ('{...}POST')")."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            raise ValueError("Request too large.")
        return self.rfile.read(length).decode("utf-8", errors="replace")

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
            cookie = f"{self._cookie_name()}={self.server.token}; Path=/; HttpOnly; SameSite=Strict"
            rest = {k: v for k, v in query.items() if k != "token"}
            location = url.path + ("?" + urlencode(rest) if rest else "")
            return self._reply(303, b"", headers={"Set-Cookie": cookie, "Location": location or "/"})
        if not self._authorized():
            if url.path == "/":
                return self._reply(401, RETRY_PAGE, "text/html; charset=utf-8")
            return self._reply(401, NO_ACCESS.encode("utf-8"))
        if url.path == "/api/events":
            return self._events(query.get("client", ""))
        return self._static(url.path)

    def do_OPTIONS(self):
        if self.server.token is not None:
            return self._reply(405, b"Not allowed.")
        self._reply(204)

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        try:
            body = self._body()
        except ValueError as exc:
            return self._reply(413, str(exc).encode("utf-8"))
        if not self._host_ok() or not self._same_origin():
            return self._reply(403, b"Forbidden.")
        if not self._authorized():
            return self._reply(
                401,
                b"Quark's access token changed (was `quark web` restarted?). "
                b"Open the URL it printed in the terminal again.",
            )
        path = urlsplit(self.path).path
        client = self._query().get("client", "")
        if not client:
            return self._reply(400, b"Missing client id.")
        try:
            if path == "/api/start":
                options = json.loads(body or "{}")
                if not isinstance(options, dict) or not isinstance(options.get("workspace", ""), (str, type(None))):
                    raise ValueError("The request body must be an object with a text workspace.")
                workspace = (options.get("workspace") or "").strip() or self.server.workspace
                self.server.cores.start(client, workspace)
            elif path == "/api/send":
                core = self.server.cores.get(client)
                if core is None:
                    return self._reply(409, b"No core for this page; start one first.")
                core.send(body)
            elif path == "/api/stop":
                self.server.cores.stop(client)
            else:
                return self._reply(404, b"Not found.")
        except (ValueError, OSError) as exc:
            return self._reply(400, str(exc).encode("utf-8"))
        self._reply(204)

    # -- endpoints

    def _static(self, path: str) -> None:
        if path in ("", "/"):
            path = "/index.html"
        root = STATIC_DIR.resolve()
        target = (root / path.lstrip("/")).resolve()
        if root not in target.parents or not target.is_file():
            if not (root / "index.html").is_file():
                return self._reply(500, b"The web UI isn't built: run `npm run build:web` in desktop/.")
            return self._reply(404, b"Not found.")
        body = target.read_bytes()
        if target.name == "index.html":
            boot = json.dumps({"workspace": self.server.workspace, "version": __version__})
            script = f"<script>window.__QUARK_WEB__ = {boot.replace('<', chr(92) + 'u003c')};</script>"
            body = body.replace(b"<head>", b"<head>" + script.encode("utf-8"), 1)
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "image/svg+xml"):
            content_type += "; charset=utf-8"
        self._reply(200, body, content_type)

    def _events(self, client: str) -> None:
        core = self.server.cores.get(client)
        if core is None:
            return self._reply(404, b"No core for this page.")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self._cors()
        self.end_headers()
        self.close_connection = True
        core.listening += 1
        try:
            while self.server.cores.get(client) is core:
                try:
                    kind, data = core.lines.get(timeout=HEARTBEAT)
                except queue.Empty:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    continue
                try:
                    self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode("utf-8"))
                    self.wfile.flush()
                except OSError:
                    core.lines.put((kind, data))  # not delivered: the page's next stream gets it
                    raise
                if kind == "exit":
                    break
        except OSError:
            pass
        finally:
            core.listening -= 1
            core.last_seen = time.monotonic()


# ---------------------------------------------------------------------------- entry point


def _saved_token() -> str:
    """The access token, kept in ~/.quark/web-token so a restarted `quark web` still accepts the
    cookie an open tab already has (no new URL to copy each time). Delete the file to rotate it."""
    path = config.CONFIG_DIR / "web-token"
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


def serve_web(args: argparse.Namespace) -> int:
    if not (STATIC_DIR / "index.html").is_file():
        print("Error: the web UI isn't built (quark/web_ui/index.html is missing).", file=sys.stderr)
        return 1
    host = getattr(args, "host", None) or "127.0.0.1"
    port = getattr(args, "port", None) or 8765
    workspace = str(Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve())
    token = _saved_token()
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
    if getattr(args, "open", False):
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.cores.stop_all()
        server.server_close()
    return 0
