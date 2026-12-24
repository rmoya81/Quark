"""A relay for reaching `quark web` from a phone without Tailscale or an open port.

    quark relay serve [--host 0.0.0.0] [--port 8790]      the relay (anyone can host one)
    quark web --relay wss://relay.example.com             the computer, reached through it
    quark relay connect 'quark://relay?...' [--port N]    a laptop's end of the tunnel (the
                                                          Android app has its own)

The computer dials out to the relay over a WebSocket and waits in a "room". Each connection a
phone opens goes through the relay to the computer as a WebSocket of its own; the relay only
copies bytes between the two. Inside goes TLS 1.3 from the phone to the computer: the computer
is the TLS server with a certificate of its own (made once, ~/.quark/relay.json), and the phone
checks the SHA-256 of its public key (the "pin", carried by the pairing QR) before it sends a
single byte. So the relay sees who talks to whom, when and how much, and nothing else: it can't
read, change or answer in the computer's name. Inside the tunnel is the usual `quark web` HTTP,
with its pairing codes and device keys: the relay reaching the computer gets the sign-in page.

Well-known cryptography only: TLS 1.3 from the `ssl` module (OpenSSL) over memory buffers, a
self-signed P-256 certificate made with `cryptography`, and public-key pinning. Design and
threat model: docs/relay.md.

Needs the `relay` extra (`pip install "quark-ai[relay]"`): websockets and cryptography.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import ssl
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from . import config
from .lazy import lazy_import

# asyncio only runs the relay itself: `quark --help` and every other command read this module
# for its options, and shouldn't pay for loading asyncio (see quark/lazy.py).
asyncio = lazy_import("asyncio")

ROOM_KEY_HEADER = "X-Quark-Room-Key"
LINK_PREFIX = "quark://relay"
RELAY_PEER = ("relay", 0)  # the client address `quark web` sees for what comes through the relay
INSTALL_HINT = 'The relay needs two more packages: pip install "quark-ai[relay]" (websockets, cryptography).'

MAX_MESSAGE = 1 << 20  # largest WebSocket message the relay and both ends accept
CHUNK = 64 * 1024
HANDSHAKE_SECONDS = 10.0  # for the TLS handshake through the relay
ACCEPT_SECONDS = 10.0  # for the computer to pick up a phone's connection
PC_STREAMS = 32  # connections through the relay the computer serves at once
ROOM_STREAMS = 64  # connections the relay keeps open per room
MAX_ROOMS = 2000
PER_ADDRESS = 200  # WebSocket connections to the relay from one address

_ROOM = re.compile(r"[A-Za-z0-9_-]{43}")
_PIN = re.compile(r"[A-Za-z0-9_-]{43}")
_SID = re.compile(r"[A-Za-z0-9_-]{16,64}")
_CODE = re.compile(r"[A-Za-z0-9_-]{8,128}")


class RelayError(Exception):
    """Something the user can fix: a bad link, a missing package, an unreachable relay."""


def available() -> bool:
    try:
        import cryptography  # noqa: F401
        import websockets  # noqa: F401
    except ImportError:
        return False
    return True


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def room_for(secret: str) -> str:
    """The room a computer waits in: the SHA-256 of its secret. The relay checks the computer
    knows the secret, so whoever learns the room (it's in the QR) can't take the computer's place."""
    return _b64(hashlib.sha256(secret.encode("ascii")).digest())


def spki_pin(cert_der: bytes) -> str:
    """SHA-256 of a certificate's public key (SubjectPublicKeyInfo), as Android's and OkHttp's
    certificate pinning use it: what the phone checks the computer by."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    key = x509.load_der_x509_certificate(cert_der).public_key()
    spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return _b64(hashlib.sha256(spki).digest())


# ---------------------------------------------------------------------------- the computer's identity


def identity_path() -> Path:
    return config.CONFIG_DIR / "relay.json"


@dataclass
class Identity:
    secret: str  # proves to the relay this computer owns its room
    cert_pem: str
    key_pem: str

    @property
    def room(self) -> str:
        return room_for(self.secret)

    @property
    def pin(self) -> str:
        return spki_pin(ssl.PEM_cert_to_DER_cert(self.cert_pem))

    def server_context(self) -> ssl.SSLContext:
        """TLS 1.3 only, with this computer's certificate. load_cert_chain wants files: the key
        is written to a 0600 file in ~/.quark for the moment it takes, then removed."""
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".relay-", suffix=".pem", dir=config.CONFIG_DIR)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as handle:
                handle.write(self.key_pem + self.cert_pem)
            context.load_cert_chain(name)
        finally:
            os.unlink(name)
        return context


def _new_identity() -> Identity:
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "quark web")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        # The phone checks the pin, not the dates: a long life spares a new QR every year.
        .not_valid_after(now + datetime.timedelta(days=3650 * 3))
        .sign(key, hashes.SHA256())
    )
    return Identity(
        secret=secrets.token_urlsafe(32),
        cert_pem=cert.public_bytes(serialization.Encoding.PEM).decode("ascii"),
        key_pem=key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode("ascii"),
    )


def load_identity(create: bool = True, path: Path | None = None) -> Identity | None:
    """The computer's room secret and certificate, made the first time (0600)."""
    path = path or identity_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Identity(data["secret"], data["cert"], data["key"])
    except (OSError, ValueError, KeyError, TypeError):
        if not create:
            return None
    identity = _new_identity()
    save_identity(identity, path)
    return identity


def save_identity(identity: Identity, path: Path | None = None) -> None:
    path = path or identity_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps({"secret": identity.secret, "cert": identity.cert_pem, "key": identity.key_pem}, indent=2)
    fd = os.open(path.with_suffix(".tmp"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(data + "\n")
    os.replace(path.with_suffix(".tmp"), path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def reset_identity(path: Path | None = None) -> Identity:
    """A new room and certificate: every phone paired through the relay needs a new QR."""
    identity = _new_identity()
    save_identity(identity, path)
    return identity


# ---------------------------------------------------------------------------- the link in the QR


def check_relay_url(url: str) -> str:
    """The relay's address: ws:// or wss://, a host, maybe a path; no user, query or fragment."""
    url = (url or "").strip()
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 (raises on a bad port)
    except ValueError as exc:
        raise RelayError(f"Not a relay address: {url!r} ({exc}).") from None
    if parts.scheme not in ("ws", "wss") or not parts.hostname or parts.username or parts.query or parts.fragment:
        raise RelayError(f"Give the relay as wss://host[:port][/path] (or ws:// on a trusted network), not {url!r}.")
    return f"{parts.scheme}://{parts.netloc.lower()}{parts.path.rstrip('/')}"


def make_link(relay_url: str, room: str, pin: str, code: str | None = None) -> str:
    """`quark://relay?url=...&room=...&pin=...&pair=...`: what the QR carries."""
    params = {"url": relay_url, "room": room, "pin": pin}
    if code:
        params["pair"] = code
    return f"{LINK_PREFIX}?{urlencode(params, quote_via=quote)}"


def parse_link(text: str) -> dict:
    """The parts of a relay link, checked. Raises RelayError."""
    text = (text or "").strip()
    if not text.startswith(LINK_PREFIX + "?"):
        raise RelayError("Not a relay pairing link (it starts with quark://relay?).")
    query = {k: v[-1] for k, v in parse_qs(text[len(LINK_PREFIX) + 1:]).items()}
    url = check_relay_url(query.get("url", ""))
    room, pin, code = query.get("room", ""), query.get("pin", ""), query.get("pair")
    if not _ROOM.fullmatch(room) or not _PIN.fullmatch(pin):
        raise RelayError("The relay link is damaged (room or pin). Make a new QR on the computer.")
    if code is not None and not _CODE.fullmatch(code):
        raise RelayError("The relay link is damaged (pairing code). Make a new QR on the computer.")
    return {"url": url, "room": room, "pin": pin, "pair": code}


# ---------------------------------------------------------------------------- TLS over a WebSocket


class PinMismatch(Exception):
    pass


async def _tls_handshake(ws, tls: ssl.SSLObject, incoming: ssl.MemoryBIO, outgoing: ssl.MemoryBIO) -> None:
    while True:
        try:
            tls.do_handshake()
        except ssl.SSLWantReadError:
            data = outgoing.read()
            if data:
                await ws.send(data)
            message = await ws.recv()
            if not isinstance(message, bytes):
                raise ssl.SSLError("text frame in a TLS stream")
            incoming.write(message)
            continue
        data = outgoing.read()
        if data:
            await ws.send(data)
        return


async def _pump(ws, tls: ssl.SSLObject, incoming, outgoing, reader, writer) -> None:
    """Plain bytes from the local socket out as TLS records, and back, until either side ends."""

    async def flush():
        data = outgoing.read()
        if data:
            await ws.send(data)

    async def from_ws():
        async for message in ws:
            if not isinstance(message, bytes):
                return
            incoming.write(message)
            while True:
                try:
                    data = tls.read(CHUNK)
                except ssl.SSLWantReadError:
                    break
                except ssl.SSLZeroReturnError:  # the other end said close_notify
                    return
                if not data:
                    return
                writer.write(data)
            await flush()  # TLS 1.3 may answer (key update)
            await writer.drain()

    async def to_ws():
        while True:
            data = await reader.read(CHUNK)
            if not data:
                break
            tls.write(data)
            await flush()
        try:
            tls.unwrap()
        except ssl.SSLError:
            pass
        await flush()

    tasks = [asyncio.ensure_future(from_ws()), asyncio.ensure_future(to_ws())]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None and not _ended(exc):
                raise exc
    finally:
        for task in tasks:
            task.cancel()
        try:
            writer.close()
        except Exception:
            pass
        try:
            await ws.close()
        except Exception:
            pass


def _ended(exc: BaseException) -> bool:
    """Errors that only mean one side went away."""
    from websockets.exceptions import ConnectionClosed

    return isinstance(exc, (ConnectionError, ConnectionClosed, ssl.SSLError, asyncio.CancelledError))


def _endpoint(base: str, *parts: str) -> str:
    return "/".join([base.rstrip("/"), "v1", *parts])


def _connect(url: str, headers: dict | None = None):
    from websockets.asyncio.client import connect

    return connect(
        url,
        additional_headers=headers or {},
        max_size=MAX_MESSAGE,
        open_timeout=HANDSHAKE_SECONDS,
        ping_interval=20,
        ping_timeout=20,
        compression=None,  # TLS records don't compress, and compression leaks lengths
        user_agent_header="quark",
    )


# ---------------------------------------------------------------------------- the computer's end


class ComputerLink:
    """Keeps `quark web` waiting in its room on the relay and serves each connection that comes
    through it: TLS here, then the plain bytes go to the web server as a request from RELAY_PEER.

    `serve(sock, address)` takes the local end of a socket pair (WebServer.process_request)."""

    def __init__(self, url: str, serve: Callable[[socket.socket, tuple], None], identity: Identity | None = None):
        self.url = check_relay_url(url)
        self.serve = serve
        self.identity = identity or load_identity()
        self.context = self.identity.server_context()
        self.state = "connecting"
        self.error: str | None = None
        self.online = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop: asyncio.Event | None = None

    def link(self, code: str | None = None) -> str:
        return make_link(self.url, self.identity.room, self.identity.pin, code)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="quark-relay", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._loop is not None and self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        streams = asyncio.Semaphore(PC_STREAMS)
        headers = {ROOM_KEY_HEADER: self.identity.secret}
        delay = 1.0
        stopping = asyncio.ensure_future(self._stop.wait())
        tasks: set[asyncio.Task] = set()
        while not self._stop.is_set():
            try:
                async with _connect(_endpoint(self.url, "listen", self.identity.room), headers) as ws:
                    self.state, self.error, delay = "online", None, 1.0
                    self.online.set()
                    reading = asyncio.ensure_future(self._read_control(ws, streams, tasks))
                    await asyncio.wait([reading, stopping], return_when=asyncio.FIRST_COMPLETED)
                    reading.cancel()
            except Exception as exc:  # unreachable, refused, dropped: try again a bit later
                self.error = _describe(exc)
            self.online.clear()
            if self._stop.is_set():
                break
            self.state = "connecting"
            try:
                await asyncio.wait_for(asyncio.shield(stopping), timeout=delay)
            except asyncio.TimeoutError:
                pass
            delay = min(delay * 2, 60.0)
        for task in tasks:
            task.cancel()
        self.state = "stopped"

    async def _read_control(self, ws, streams, tasks) -> None:
        async for message in ws:
            try:
                sid = json.loads(message).get("open")
            except (ValueError, AttributeError):
                continue
            if isinstance(sid, str) and _SID.fullmatch(sid):
                task = asyncio.ensure_future(self._stream(sid, streams))
                tasks.add(task)
                task.add_done_callback(tasks.discard)

    async def _stream(self, sid: str, streams: asyncio.Semaphore) -> None:
        if streams.locked():
            return  # too many at once: the relay gives up on this one after ACCEPT_SECONDS
        async with streams:
            headers = {ROOM_KEY_HEADER: self.identity.secret}
            try:
                async with _connect(_endpoint(self.url, "accept", self.identity.room, sid), headers) as ws:
                    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
                    tls = self.context.wrap_bio(incoming, outgoing, server_side=True)
                    await asyncio.wait_for(_tls_handshake(ws, tls, incoming, outgoing), HANDSHAKE_SECONDS)
                    near, far = socket.socketpair()
                    try:
                        self.serve(far, RELAY_PEER)
                    except Exception:
                        far.close()
                        near.close()
                        raise
                    reader, writer = await asyncio.open_connection(sock=near, limit=CHUNK * 4)
                    await _pump(ws, tls, incoming, outgoing, reader, writer)
            except Exception as exc:
                if not _ended(exc) and not isinstance(exc, asyncio.TimeoutError):
                    print(f"Relay: a connection failed ({_describe(exc)}).", file=sys.stderr)


def _describe(exc: BaseException) -> str:
    text = str(exc) or exc.__class__.__name__
    return text if len(text) < 200 else text[:200] + "…"


# ---------------------------------------------------------------------------- the phone's end


class Tunnel:
    """The phone's (or a laptop's) end: listens on 127.0.0.1:port and carries each connection a
    browser opens through the relay to the computer, refusing any computer whose public key
    doesn't match the link's pin. The Android app does the same in Kotlin (RelayTunnel.kt)."""

    def __init__(self, link: dict | str, port: int = 0, host: str = "127.0.0.1"):
        self.link = parse_link(link) if isinstance(link, str) else link
        self.host, self.port = host, port
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_3
        # The computer's certificate is its own, signed by nobody: what vouches for it is the
        # pin, checked right after the handshake and before any request goes out.
        self.context.check_hostname = False
        self.context.verify_mode = ssl.CERT_NONE
        self.refused = 0  # connections cut because the pin didn't match
        self.last_error: str | None = None
        self._server: asyncio.base_events.Server | None = None

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._client, self.host, self.port, limit=CHUNK * 4)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    def check_pin(self, tls: ssl.SSLObject) -> None:
        der = tls.getpeercert(binary_form=True)
        if not der or not hmac.compare_digest(spki_pin(der), self.link["pin"]):
            self.refused += 1
            raise PinMismatch("the computer at the other end isn't the one paired (pin mismatch): the relay may be hostile")

    async def _client(self, reader, writer) -> None:
        try:
            async with _connect(_endpoint(self.link["url"], "connect", self.link["room"])) as ws:
                incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
                tls = self.context.wrap_bio(incoming, outgoing, server_side=False)
                await asyncio.wait_for(_tls_handshake(ws, tls, incoming, outgoing), HANDSHAKE_SECONDS)
                self.check_pin(tls)
                await _pump(ws, tls, incoming, outgoing, reader, writer)
        except Exception as exc:
            self.last_error = _describe(exc)
            if isinstance(exc, PinMismatch):
                print(f"Relay: refused: {exc}.", file=sys.stderr)
            writer.close()


# ---------------------------------------------------------------------------- the relay


class Relay:
    """Pairs the computer waiting in a room with each connection a phone opens to that room,
    and copies bytes between them. It never sees inside: that's TLS between the two ends."""

    def __init__(self):
        self.rooms: dict[str, object] = {}  # room -> the computer's control WebSocket
        self.streams: dict[str, int] = {}  # room -> connections open
        self.pending: dict[str, tuple[str, asyncio.Future]] = {}  # stream id -> (room, accept)
        self.addresses: dict[str, int] = {}

    async def handler(self, ws) -> None:
        address = (ws.remote_address or ("?",))[0]
        if self.addresses.get(address, 0) >= PER_ADDRESS:
            await ws.close(1013, "too many connections")
            return
        self.addresses[address] = self.addresses.get(address, 0) + 1
        try:
            parts = urlsplit(ws.request.path).path.strip("/").split("/")
            if len(parts) == 3 and parts[:2] == ["v1", "listen"] and _ROOM.fullmatch(parts[2]):
                await self._listen(ws, parts[2])
            elif len(parts) == 3 and parts[:2] == ["v1", "connect"] and _ROOM.fullmatch(parts[2]):
                await self._connect(ws, parts[2])
            elif len(parts) == 4 and parts[:2] == ["v1", "accept"] and _ROOM.fullmatch(parts[2]) and _SID.fullmatch(parts[3]):
                await self._accept(ws, parts[2], parts[3])
            else:
                await ws.close(4400, "unknown path")
        finally:
            self.addresses[address] -= 1
            if not self.addresses[address]:
                del self.addresses[address]

    def _owner(self, ws, room: str) -> bool:
        given = ws.request.headers.get(ROOM_KEY_HEADER) or ""
        try:
            return hmac.compare_digest(room_for(given), room)
        except (UnicodeEncodeError, ValueError):
            return False

    async def _listen(self, ws, room: str) -> None:
        if not self._owner(ws, room):
            await ws.close(4403, "not this room's computer")
            return
        if room not in self.rooms and len(self.rooms) >= MAX_ROOMS:
            await ws.close(1013, "relay full")
            return
        old = self.rooms.get(room)
        self.rooms[room] = ws
        if old is not None:  # the same computer again (restarted, network changed)
            await old.close(4000, "replaced")
        try:
            async for _ in ws:
                pass
        finally:
            if self.rooms.get(room) is ws:
                del self.rooms[room]

    async def _connect(self, ws, room: str) -> None:
        computer = self.rooms.get(room)
        if computer is None:
            await ws.close(4404, "computer offline")
            return
        if self.streams.get(room, 0) >= ROOM_STREAMS:
            await ws.close(1013, "too many connections")
            return
        sid = secrets.token_urlsafe(18)
        accepted: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[sid] = (room, accepted)
        self.streams[room] = self.streams.get(room, 0) + 1
        done = None
        try:
            try:
                await computer.send(json.dumps({"open": sid}))
                other, done = await asyncio.wait_for(accepted, ACCEPT_SECONDS)
            except Exception:
                await ws.close(4408, "the computer didn't answer")
                return
            finally:
                self.pending.pop(sid, None)
            await self.pipe(ws, other)
        finally:
            if done is not None:
                done.set()
            self.streams[room] -= 1
            if not self.streams[room]:
                del self.streams[room]

    async def _accept(self, ws, room: str, sid: str) -> None:
        if not self._owner(ws, room):
            await ws.close(4403, "not this room's computer")
            return
        found = self.pending.get(sid)
        if found is None or found[0] != room or found[1].done():
            await ws.close(4404, "no such connection")
            return
        done = asyncio.Event()
        found[1].set_result((ws, done))
        await done.wait()

    async def pipe(self, a, b) -> None:
        """Copies messages both ways until either side closes. Kept as a method so the tests'
        hostile relays can watch or change what goes through."""
        await _copy_both(a, b, lambda data, _: data)


async def _copy_both(a, b, change: Callable[[bytes, str], bytes | None]) -> None:
    from websockets.exceptions import ConnectionClosed

    async def copy(src, dst, direction):
        try:
            async for message in src:
                if not isinstance(message, bytes):
                    return
                message = change(message, direction)
                if message is None:
                    continue
                await dst.send(message)
        except ConnectionClosed:
            pass

    tasks = [asyncio.ensure_future(copy(a, b, "up")), asyncio.ensure_future(copy(b, a, "down"))]
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await asyncio.gather(a.close(), b.close(), return_exceptions=True)


async def run_relay(host: str, port: int, relay: Relay | None = None, ssl_context: ssl.SSLContext | None = None,
                    ready: Callable[[int], None] | None = None) -> None:
    from websockets.asyncio.server import serve

    relay = relay or Relay()
    async with serve(
        relay.handler, host, port, max_size=MAX_MESSAGE, ssl=ssl_context, compression=None,
        ping_interval=20, ping_timeout=20, server_header="quark-relay",
    ) as server:
        bound = next(iter(server.sockets)).getsockname()[1]
        if ready is not None:
            ready(bound)
        await server.serve_forever()


# ---------------------------------------------------------------------------- CLI


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser(
        "relay",
        help="Reach `quark web` from a phone without Tailscale: an optional relay that can't read "
        "anything (end-to-end TLS). See docs/relay.md.",
    )
    sub = parser.add_subparsers(dest="relay_command")
    serve_parser = sub.add_parser("serve", help="Run a relay (on a server of yours).")
    serve_parser.add_argument("--host", default="127.0.0.1", help="Address to listen on (default 127.0.0.1, behind a proxy such as Caddy; 0.0.0.0 for all).")
    serve_parser.add_argument("--port", type=int, default=8790, help="Port (default 8790).")
    serve_parser.add_argument("--cert", help="TLS certificate (PEM) to serve wss:// directly, without a proxy in front.")
    serve_parser.add_argument("--key", help="Its private key (PEM).")
    connect_parser = sub.add_parser("connect", help="This device's end of the tunnel, for a browser (the Android app has its own).")
    connect_parser.add_argument("link", help="The quark://relay?... link of the computer's QR (`quark web --pair`).")
    connect_parser.add_argument("--port", type=int, default=8791, help="Local port the browser opens (default 8791).")
    sub.add_parser("reset", help="New room and certificate for this computer: phones paired through the relay need a new QR.")
    sub.add_parser("status", help="This computer's relay settings.")


def run(args: argparse.Namespace) -> int:
    command = getattr(args, "relay_command", None)
    if command is None:
        print("Usage: quark relay serve | connect LINK | reset | status (see docs/relay.md)", file=sys.stderr)
        return 2
    if not available():
        print(f"Error: {INSTALL_HINT}", file=sys.stderr)
        return 1
    if command == "serve":
        context = None
        if args.cert or args.key:
            if not (args.cert and args.key):
                print("Error: give both --cert and --key.", file=sys.stderr)
                return 2
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(args.cert, args.key)
        scheme = "wss" if context else "ws"

        def ready(port: int) -> None:
            print(f"Quark relay on {scheme}://{args.host}:{port}", file=sys.stderr)
            print("It only pairs and copies encrypted bytes. Put it behind HTTPS (wss://) for the outside.", file=sys.stderr)
            sys.stderr.flush()

        try:
            asyncio.run(run_relay(args.host, args.port, ssl_context=context, ready=ready))
        except KeyboardInterrupt:
            pass
        except OSError as exc:
            print(f"Error: can't listen on {args.host}:{args.port} ({exc}).", file=sys.stderr)
            return 1
        return 0
    if command == "connect":
        try:
            link = parse_link(args.link)
        except RelayError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        return _connect_forever(link, args.port)
    if command == "reset":
        identity = reset_identity()
        print(f"New room and certificate (pin {identity.pin}).")
        print("Restart `quark web`, then pair each phone again with a new QR. Old ones can't reach this computer any more.")
        return 0
    if command == "status":
        url = config.load_saved_config().get("web_relay")
        identity = load_identity(create=False)
        print(f"Relay: {url or 'off'} (\"web_relay\" in ~/.quark/config.json; `quark web --relay URL|off`)")
        print(f"Pin: {identity.pin if identity else '(made the first time quark web uses the relay)'}")
        return 0
    return 2


def _connect_forever(link: dict, port: int) -> int:
    tunnel = Tunnel(link, port)

    async def main():
        try:
            bound = await tunnel.start()
        except OSError as exc:
            print(f"Error: can't listen on 127.0.0.1:{port} ({exc}). Try another --port.", file=sys.stderr)
            return 1
        start = f"http://127.0.0.1:{bound}/"
        if link.get("pair"):
            start += f"?pair={link['pair']}"
        print(f"Tunnel to the computer through {link['url']}", file=sys.stderr)
        print(f"Open in your browser:  {start}", file=sys.stderr)
        print("Press Ctrl+C to stop.", file=sys.stderr)
        sys.stderr.flush()
        await asyncio.Event().wait()
        return 0

    try:
        return asyncio.run(main())
    except KeyboardInterrupt:
        return 0


def configured_url(override: str | None = None) -> str | None:
    """The relay `quark web` waits on: --relay (saved as "web_relay"), or the saved one; None if off."""
    saved = config.load_saved_config()
    if override:
        if override == "off":
            if "web_relay" in saved:
                saved.pop("web_relay")
                config.save_config(saved)
            return None
        url = check_relay_url(override)
        if saved.get("web_relay") != url:
            saved["web_relay"] = url
            config.save_config(saved)
        return url
    value = saved.get("web_relay")
    return check_relay_url(value) if isinstance(value, str) and value else None


def wait_online(link: ComputerLink, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if link.online.wait(0.1):
            return True
    return False
