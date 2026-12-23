"""The optional relay (quark/relay.py): phone -> relay -> `quark web`, end-to-end TLS, and what a
hostile relay can't do."""

from __future__ import annotations

import asyncio
import http.client
import json
import ssl
import sys
import threading

import pytest

pytest.importorskip("websockets")
pytest.importorskip("cryptography")

from quark import config, relay, webui  # noqa: E402
from tests.test_webui import request, server  # noqa: E402,F401 - the fixture


class Loop:
    """An asyncio loop in a thread of its own, for the relay and the tunnel."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def run(self, coro, timeout=15):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def close(self):
        async def cancel_all():
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        self.run(cancel_all())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


class Recording(relay.Relay):
    """Keeps every byte it carries; can also flip one bit of what goes to the phone."""

    def __init__(self, tamper_after: int | None = None):
        super().__init__()
        self.seen = bytearray()
        self.tamper_after = tamper_after
        self.down = 0

    async def pipe(self, a, b):
        def change(data, direction):
            self.seen.extend(data)
            if direction == "down":
                self.down += 1
                if self.tamper_after is not None and self.down == self.tamper_after:
                    data = bytearray(data)
                    data[len(data) // 2] ^= 1
                    return bytes(data)
            return data

        await relay._copy_both(a, b, change)


class Impostor(relay.Relay):
    """Answers the phone's TLS itself, with a certificate of its own, hoping to read the request."""

    def __init__(self):
        super().__init__()
        self.plaintext = b""
        self.identity = relay._new_identity()

    async def pipe(self, phone, computer):
        context = self.identity.server_context()
        incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        tls = context.wrap_bio(incoming, outgoing, server_side=True)
        try:
            await relay._tls_handshake(phone, tls, incoming, outgoing)
            incoming.write(await asyncio.wait_for(phone.recv(), 3))
            self.plaintext = tls.read(65536)
        except Exception:
            pass
        await computer.close()
        await phone.close()


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "quark-home"
    path.mkdir()
    monkeypatch.setattr(config, "CONFIG_DIR", path)
    monkeypatch.setattr(config, "load_saved_config", lambda: {})
    return path


def start(server, home, relay_obj):
    """The relay, `quark web` waiting on it, and a tunnel: returns (loop, tunnel, link)."""
    loop = Loop()
    ready = threading.Event()
    bound = {}

    def on_ready(port):
        bound["port"] = port
        ready.set()

    asyncio.run_coroutine_threadsafe(relay.run_relay("127.0.0.1", 0, relay_obj, ready=on_ready), loop.loop)
    assert ready.wait(10)
    link = relay.ComputerLink(f"ws://127.0.0.1:{bound['port']}", server.process_request,
                              relay.load_identity(path=home / "relay.json"))
    server.relay = link
    link.start()
    assert relay.wait_online(link, 10)
    tunnel = relay.Tunnel(link.link())
    loop.run(tunnel.start())
    return loop, tunnel, link


def stop(loop, tunnel, link):
    loop.run(tunnel.close())
    link.stop()
    loop.close()


def via(tunnel, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", tunnel.port, timeout=10)
    hdrs = {"Host": f"127.0.0.1:{tunnel.port}"}
    hdrs.update(headers or {})
    conn.request(method, path, body=body, headers=hdrs)
    res = conn.getresponse()
    return res.status, res.getheader("Set-Cookie"), res.read()


def test_link_round_trip_and_bad_links():
    link = relay.make_link("wss://relay.example/q", "r" * 43, "p" * 43, "code1234")
    assert link.startswith("quark://relay?")
    assert relay.parse_link(link) == {"url": "wss://relay.example/q", "room": "r" * 43, "pin": "p" * 43, "pair": "code1234"}
    for bad in (
        "https://relay.example/?pair=x",
        relay.make_link("wss://relay.example", "short", "p" * 43),
        link.replace("wss%3A", "https%3A"),
        relay.make_link("wss://user@relay.example", "r" * 43, "p" * 43),
    ):
        with pytest.raises(relay.RelayError):
            relay.parse_link(bad)


def test_identity_is_private_and_stable(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    first = relay.load_identity(path=tmp_path / "relay.json")
    if sys.platform != "win32":  # Windows has no owner-only mode bits
        assert (tmp_path / "relay.json").stat().st_mode & 0o777 == 0o600
    again = relay.load_identity(path=tmp_path / "relay.json")
    assert (again.room, again.pin) == (first.room, first.pin)
    new = relay.reset_identity(tmp_path / "relay.json")
    assert new.room != first.room and new.pin != first.pin
    assert not list(tmp_path.glob(".relay-*"))  # the key's moment on disk for ssl is gone


def test_end_to_end_through_the_relay(server, home):
    recorder = Recording()
    loop, tunnel, link = start(server, home, recorder)
    try:
        # Not signed in: the usual sign-in wall, through the tunnel.
        assert via(tunnel, "GET", "/api/me")[0] == 401
        # A made-up pairing code gets nothing; the real one a device key, as the relay's cookie.
        assert via(tunnel, "POST", "/api/pair", json.dumps({"code": "made-up-code-123"}))[0] == 403
        code = server.pairing.new()
        status, cookie, body = via(tunnel, "POST", "/api/pair", json.dumps({"code": code, "key": True}))
        assert status == 200 and cookie.startswith("quark_web_token_relay=qd_")
        key = json.loads(body)["key"]
        jar = {"Cookie": f"quark_web_token_relay={key}"}
        status, _, body = via(tunnel, "GET", "/api/me", headers=jar)
        assert status == 200 and json.loads(body)["device"]["id"]
        # A big answer comes through whole (many TLS records, many WebSocket messages).
        assert via(tunnel, "GET", "/", headers=jar)[0] == 200
        # What comes through the relay is never "this computer", even with the computer's token.
        token = {"Cookie": "quark_web_token_relay=secret-token"}
        assert via(tunnel, "POST", "/api/phone?client=a", headers=token)[0] == 403
        # Only a loopback Host (the tunnel's), and an Origin that matches it.
        assert via(tunnel, "GET", "/api/me", headers={**jar, "Host": "evil.example"})[0] == 403
        bad_origin = {**jar, "Origin": "http://evil.example"}
        assert via(tunnel, "POST", "/api/stop?client=x", headers=bad_origin)[0] == 403
        # The relay carried all that and saw none of it.
        seen = bytes(recorder.seen)
        assert len(seen) > 10_000
        for secret in (code.encode(), key.encode(), b"qd_", b"HTTP/1.1", b"secret-token", b"/api/"):
            assert secret not in seen
    finally:
        stop(loop, tunnel, link)


def test_the_qr_carries_the_relay_link(server, home):
    loop, tunnel, link = start(server, home, relay.Relay())
    try:
        port = server.server_address[1]
        _, res = request(server, "POST", "/api/phone?client=a", headers={"Host": f"localhost:{port}"})
        answer = json.loads(res.read())
        parsed = relay.parse_link(answer["url"])
        assert res.status == 200 and parsed["pin"] == link.identity.pin and parsed["room"] == link.identity.room
        assert "secret-token" not in answer["url"]
        assert server.pairing.use(parsed["pair"])  # a real, fresh code
    finally:
        stop(loop, tunnel, link)


def test_an_impostor_relay_learns_nothing(server, home):
    impostor = Impostor()
    loop, tunnel, link = start(server, home, impostor)
    try:
        with pytest.raises((ConnectionError, http.client.HTTPException, OSError)):
            via(tunnel, "GET", "/api/me", headers={"Cookie": "quark_web_token_relay=qd_very-secret"})
        assert tunnel.refused == 1
        assert impostor.plaintext == b""  # the tunnel checked the pin before sending anything
    finally:
        stop(loop, tunnel, link)


def test_a_changed_byte_cuts_the_connection(server, home):
    loop, tunnel, link = start(server, home, Recording(tamper_after=3))
    try:
        try:
            status, _, body = via(tunnel, "GET", "/")
        except (ConnectionError, http.client.HTTPException, OSError):
            return  # cut: what we want
        pytest.fail(f"a tampered stream was delivered ({status}, {len(body)} bytes)")
    finally:
        stop(loop, tunnel, link)


def test_nobody_else_can_take_the_computers_room(home):
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed

    loop = Loop()
    ready = threading.Event()
    bound = {}
    asyncio.run_coroutine_threadsafe(
        relay.run_relay("127.0.0.1", 0, relay.Relay(), ready=lambda p: (bound.update(port=p), ready.set())), loop.loop
    )
    assert ready.wait(10)
    room = relay.room_for("the-real-secret")

    async def try_listen(secret):
        url = f"ws://127.0.0.1:{bound['port']}/v1/listen/{room}"
        async with connect(url, additional_headers={relay.ROOM_KEY_HEADER: secret}) as ws:
            try:
                await asyncio.wait_for(ws.recv(), 1)
            except ConnectionClosed:
                return ws.close_code
            except asyncio.TimeoutError:
                return "open"

    async def try_connect():
        url = f"ws://127.0.0.1:{bound['port']}/v1/connect/{room}"
        async with connect(url) as ws:
            try:
                await ws.recv()
            except ConnectionClosed:
                return ws.close_code

    try:
        assert loop.run(try_listen("a-guess")) == 4403
        assert loop.run(try_connect()) == 4404  # nobody there: "computer offline"
        assert loop.run(try_listen("the-real-secret")) == "open"
    finally:
        loop.close()
