"""`quark web` as an app on the phone: installable (manifest, service worker, icons), lighter on
the wire (joined text, gzip, ETag), a configurable number of conversations answering at once,
and Web Push."""

from __future__ import annotations

import json
import sys
import time
import zlib
from pathlib import Path

import pytest

from quark import webpush, webui
from tests.test_web_shared import emit, scripted, start, wait_until  # noqa: F401 - fixtures
from tests.test_webui import request, server  # noqa: F401 - the fixture

ROOT = Path(webui.__file__).with_name("web_ui")


# ---------------------------------------------------------------------------- installable


def test_what_installs_the_app_is_served_without_signing_in(server):
    for path in ("/manifest.webmanifest", "/sw.js", "/offline.html", "/offline.js", "/icons/icon-192.png", "/icons/maskable-512.png"):
        _, res = request(server, "GET", path, cookie=False)
        assert res.status == 200, path
        res.read()
    # ... but nothing else: the app itself, its code and the API still need the key.
    for path in ("/", "/assets/index.js", "/api/state", "/icons/../index.html"):
        _, res = request(server, "GET", path, cookie=False)
        assert res.status in (401, 404), path
        res.read()


def test_the_manifest_makes_it_installable():
    manifest = json.loads((ROOT / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["display"] == "standalone" and manifest["start_url"] == "/" and manifest["name"]
    sizes = {(i["sizes"], i.get("purpose", "any")) for i in manifest["icons"]}
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= sizes
    for icon in manifest["icons"]:
        assert (ROOT / icon["src"].lstrip("/")).is_file()


def test_the_app_page_links_the_manifest_and_icons(server):
    _, res = request(server, "GET", "/")
    page = res.read().decode()
    assert res.status == 200
    assert '<link rel="manifest" href="/manifest.webmanifest">' in page
    assert 'rel="apple-touch-icon"' in page and 'name="theme-color"' in page
    assert '"maxAnswering": 3' in page


def test_manifest_and_worker_have_their_types(server):
    _, res = request(server, "GET", "/manifest.webmanifest", cookie=False)
    assert res.getheader("Content-Type").startswith("application/manifest+json")
    res.read()
    _, res = request(server, "GET", "/sw.js", cookie=False)
    assert res.getheader("Content-Type").startswith("application/javascript")
    assert res.getheader("Service-Worker-Allowed") == "/"


# ---------------------------------------------------------------------------- lighter


def test_files_are_asked_again_and_answered_with_304(server):
    _, res = request(server, "GET", "/assets/index.js")
    res.read()
    etag = res.getheader("ETag")
    assert res.status == 200 and etag and res.getheader("Cache-Control") == "no-cache"
    _, res = request(server, "GET", "/assets/index.js", headers={"If-None-Match": etag})
    assert res.status == 304 and res.read() == b""


def test_text_files_travel_compressed(server):
    whole = (ROOT / "assets" / "index.js").read_bytes()
    _, res = request(server, "GET", "/assets/index.js", headers={"Accept-Encoding": "gzip, deflate, br"})
    packed = res.read()
    assert res.getheader("Content-Encoding") == "gzip"
    assert zlib.decompress(packed, 31) == whole and len(packed) * 2 < len(whole)
    _, res = request(server, "GET", "/", headers={"Accept-Encoding": "gzip"})
    assert b"window.__QUARK_WEB__" in zlib.decompress(res.read(), 31)
    # Images are compressed already; and nothing is for a client that doesn't take it.
    _, res = request(server, "GET", "/icons/icon-512.png", headers={"Accept-Encoding": "gzip"}, cookie=False)
    res.read()
    assert res.getheader("Content-Encoding") is None
    _, res = request(server, "GET", "/assets/index.js", headers={"Accept-Encoding": "gzip;q=0"})
    assert res.getheader("Content-Encoding") is None and res.read() == whole


@pytest.mark.parametrize(
    "header, takes",
    [("gzip", True), ("br, gzip;q=0.5", True), ("*", True), ("gzip;q=0", False), ("br", False), (None, False)],
)
def test_accepts_gzip(header, takes):
    assert webui.accepts_gzip(header) is takes


def _sse(res, count, unpack=None):
    """`count` data lines of an event stream (gzip'd or not), as parsed JSON."""
    buffer, events = b"", []
    while len(events) < count:
        chunk = res.fp.read1(65536)
        assert chunk, "stream ended"
        buffer += unpack.decompress(chunk) if unpack else chunk
        *done, buffer = buffer.split(b"\n\n")
        for event in done:
            events += [json.loads(line[6:]) for line in event.split(b"\n") if line.startswith(b"data: ")]
    return events


def test_streamed_text_is_joined_into_fewer_events(server, scripted):
    core = start(server, "a")
    pieces = [("delta", {"turn": "t1", "text": f"w{i} "}) for i in range(40)]
    emit(server, "a", ("turn_start", {"turn": "t1"}), *pieces, ("turn_end", {"turn": "t1"}))
    wait_until(lambda: core._text is None and any('"turn_end"' in e[4] for e in core.log))
    lines = [json.loads(e[4]) for e in core.log]
    deltas = [line for line in lines if line["event"] == "delta"]
    assert "".join(d["data"]["text"] for d in deltas) == "".join(p[1]["text"] for p in pieces)
    assert len(deltas) < 5  # all printed at once: one event, perhaps split by the timer
    # Order kept: the text is between the turn's start and end.
    kinds = [line["event"] for line in lines]
    assert kinds.index("turn_start") < kinds.index("delta") and kinds[-1] == "turn_end"


def test_text_of_another_kind_or_turn_isnt_joined(server, scripted):
    core = start(server, "a")
    emit(
        server, "a",
        ("reasoning", {"turn": "t1", "text": "hmm "}),
        ("delta", {"turn": "t1", "text": "a"}),
        ("delta", {"turn": "t2", "text": "b"}),
        ("delta", {"turn": "t2", "text": "c", "agent": "sub"}),  # more than turn and text: as it is
    )
    wait_until(lambda: core._text is None and sum('"delta"' in e[4] for e in core.log) == 3)
    lines = [json.loads(e[4]) for e in core.log if '"delta"' in e[4] or '"reasoning"' in e[4]]
    assert [(line["event"], line["data"]["text"]) for line in lines] == [
        ("reasoning", "hmm "), ("delta", "a"), ("delta", "b"), ("delta", "c"),
    ]


def test_a_lone_piece_of_text_goes_out_within_the_window(server, scripted):
    core = start(server, "a")
    emit(server, "a", ("delta", {"turn": "t1", "text": "hello"}))
    wait_until(lambda: any('"hello"' in e[4] for e in core.log), timeout=webui.DELTA_WINDOW + 2)


def test_the_event_stream_travels_compressed(server, scripted):
    start(server, "a")
    _, res = request(server, "GET", "/api/events?client=a", headers={"Accept-Encoding": "gzip"})
    assert res.status == 200 and res.getheader("Content-Encoding") == "gzip"
    unpack = zlib.decompressobj(31)
    emit(server, "a", ("notice", {"text": "one"}))
    assert _sse(res, 1, unpack)[0]["data"]["text"] == "one"
    emit(server, "a", ("notice", {"text": "two"}))  # each batch arrives whole, as it's sent
    assert _sse(res, 1, unpack)[0]["data"]["text"] == "two"


# ---------------------------------------------------------------------------- answering at once


def test_max_answering(monkeypatch):
    saved = {}
    monkeypatch.setattr(webui.config, "load_saved_config", lambda: saved)
    assert webui.max_answering() == 3
    saved["web_max_answering"] = 6
    assert webui.max_answering() == 6
    assert webui.max_answering(2) == 2  # the option wins
    assert webui.max_answering(0) == 1 and webui.max_answering(500) == webui.MAX_ANSWERING_TOP
    saved["web_max_answering"] = "6"
    assert webui.max_answering() == 3


def test_max_answering_isnt_passed_to_the_cores():
    from quark.cli import build_parser

    args = build_parser().parse_args(["web", "--max-answering", "5"])
    assert args.max_answering == 5
    assert "max_answering" not in json.loads(webui._forwarded_args(args, "/w"))


# ---------------------------------------------------------------------------- Web Push

needs_crypto = pytest.mark.skipif(not webpush.available(), reason="needs the cryptography package")


def _browser_keys():
    """What a browser's PushSubscription carries, and the private key only the browser has."""
    import os

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    private = ec.generate_private_key(ec.SECP256R1())
    public = private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return private, webpush.b64url(public), webpush.b64url(os.urandom(16))


@needs_crypto
def test_only_the_browser_can_read_a_notice():
    private, p256dh, auth = _browser_keys()
    body = webpush.encrypt(b'{"title": "Quark finished"}', p256dh, auth)
    assert b"Quark" not in body
    assert body[16:20] == (4096).to_bytes(4, "big") and body[20] == 65  # aes128gcm header
    assert webpush.decrypt(body, private, auth) == b'{"title": "Quark finished"}'
    other, _, _ = _browser_keys()
    with pytest.raises(Exception):
        webpush.decrypt(body, other, auth)


@needs_crypto
def test_rfc8291_example():
    """The worked example of RFC 8291 §5: same keys and salt, same message."""
    from cryptography.hazmat.primitives.asymmetric import ec

    def key(d):
        return ec.derive_private_key(int.from_bytes(webpush.unb64url(d), "big"), ec.SECP256R1())

    body = webpush.encrypt(
        b"When I grow up, I want to be a watermelon",
        "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
        "BTBZMqHH6r4Tts7J_aSIgg",
        salt=webpush.unb64url("DGv6ra1nlYgDCS1FRnbzlw"),
        private=key("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"),
    )
    assert webpush.b64url(body) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )


@needs_crypto
def test_the_vapid_signature_checks_out():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    private = ec.generate_private_key(ec.SECP256R1())
    header = webpush.vapid_header(private, "https://fcm.googleapis.com/fcm/send/abc", now=1000)
    token, key = header.removeprefix("vapid t=").split(", k=")
    head, claims, signature = token.split(".")
    assert json.loads(webpush.unb64url(claims)) == {
        "aud": "https://fcm.googleapis.com", "exp": 1000 + 12 * 3600, "sub": webpush.CONTACT,
    }
    raw = webpush.unb64url(signature)
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), webpush.unb64url(key))
    public.verify(
        encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
        f"{head}.{claims}".encode(),
        ec.ECDSA(hashes.SHA256()),
    )


@needs_crypto
def test_sending_reaches_live_devices_and_forgets_gone_ones(tmp_path, monkeypatch):
    got = []
    _resolve_to(monkeypatch, "142.250.184.10")  # a public address, like a real push service

    def post(req):
        got.append(req)
        return 410 if "gone" in req.full_url else 201

    push = webpush.WebPush(tmp_path / "web-push.json", post=post)
    private, p256dh, auth = _browser_keys()
    for name, device in (("phone", "d1"), ("gone", "d1"), ("revoked", "d2")):
        push.subscribe({"endpoint": f"https://push.example/{name}", "keys": {"p256dh": p256dh, "auth": auth}}, device)
    if sys.platform != "win32":  # Windows has no owner-only mode bits
        assert oct((tmp_path / "web-push.json").stat().st_mode & 0o777) == "0o600"
    sent = push.send({"title": "Quark needs your OK", "urgent": True}, alive=lambda device: device == "d1")
    assert sent == 1
    assert [r.full_url for r in got] == ["https://push.example/phone", "https://push.example/gone"]
    assert got[0].headers["Urgency"] == "high" and got[0].headers["Content-encoding"] == "aes128gcm"
    assert json.loads(webpush.decrypt(got[0].data, private, auth))["title"] == "Quark needs your OK"
    assert [s["endpoint"] for s in push.subscriptions()] == ["https://push.example/phone"]
    # The same key next time: the browser's subscription is tied to it.
    assert webpush.WebPush(tmp_path / "web-push.json").public_key() == push.public_key()


@pytest.mark.parametrize(
    "sub",
    [
        None,
        {"endpoint": "http://push.example/x", "keys": {"p256dh": "a", "auth": "b"}},  # not https
        {"endpoint": "https://push.example/x", "keys": {"p256dh": "short", "auth": "AAAAAAAAAAAAAAAAAAAAAA"}},
        {"endpoint": "https://push.example/x"},
    ],
)
def test_bad_subscriptions_are_refused(sub):
    assert webpush.valid_subscription(sub) is None


@needs_crypto
def test_a_page_turns_notices_on_and_off(server):
    _, res = request(server, "GET", "/api/push")
    info = json.loads(res.read())
    assert info["available"] and len(webpush.unb64url(info["key"])) == 65
    _, p256dh, auth = _browser_keys()
    sub = {"endpoint": "https://push.example/me", "keys": {"p256dh": p256dh, "auth": auth}, "expirationTime": None}
    origin = {"Origin": f"http://127.0.0.1:{server.server_address[1]}"}
    _, res = request(server, "POST", "/api/push/subscribe", body=json.dumps({"subscription": sub}), headers=origin)
    assert res.status == 200
    assert [(s["endpoint"], s["device"]) for s in server.push.subscriptions()] == [("https://push.example/me", "computer")]
    _, res = request(server, "GET", "/api/push?endpoint=https%3A%2F%2Fpush.example%2Fme")
    assert json.loads(res.read())["subscribed"] is True
    _, res = request(server, "POST", "/api/push/unsubscribe", body=json.dumps({"endpoint": sub["endpoint"]}), headers=origin)
    assert json.loads(res.read()) == {"removed": True}
    assert server.push.subscriptions() == []
    # Not without the key, and not from another site.
    _, res = request(server, "POST", "/api/push/subscribe", body=json.dumps({"subscription": sub}), cookie=False, headers=origin)
    assert res.status == 401
    _, res = request(server, "POST", "/api/push/subscribe", body=json.dumps({"subscription": sub}), headers={"Origin": "https://evil.example"})
    assert res.status == 403


@needs_crypto
def test_a_finished_task_is_pushed_when_nobody_looks(server, scripted, monkeypatch):
    sent = []
    monkeypatch.setattr(server.push, "send", lambda notice, alive: sent.append(notice))
    server.push.subscribe({"endpoint": "https://push.example/me", "keys": {"p256dh": "x", "auth": "y"}}, "computer")
    core = start(server, "a")
    core.session = "s1"
    emit(server, "a", ("turn_start", {"turn": "t1"}), ("turn_end", {"turn": "t1"}))
    wait_until(lambda: sent)
    notice = sent[0]
    assert notice["title"] == "Quark finished" and notice["urgent"] is False
    assert notice["url"].startswith("/?") and "session=s1" in notice["url"] and "sig=" in notice["url"]
    assert notice["tag"] == f"quark-{core.id}"


@pytest.mark.parametrize(
    "endpoint, ok",
    [
        ("https://fcm.googleapis.com/fcm/send/abc", True),
        ("https://updates.push.services.mozilla.com/wpush/v2/x", True),
        ("https://web.push.apple.com/QW", True),
        ("https://ntfy.sh/up123", True),
        ("https://127.0.0.1:8771/x", False),
        ("https://localhost/x", False),
        ("https://192.168.1.1/admin", False),
        ("https://10.0.0.5/x", False),
        ("https://169.254.169.254/latest/meta-data", False),
        ("https://[::1]/x", False),
        ("https://[fd00::1]/x", False),
        ("https://router/x", False),
        ("https://nas.local/x", False),
        ("https://0.0.0.0/x", False),
    ],
)
def test_push_endpoints_on_this_computer_or_the_local_network_are_refused(endpoint, ok):
    key = webpush.b64url(b"\x04" + b"\x01" * 64)
    sub = {"endpoint": endpoint, "keys": {"p256dh": key, "auth": "AAAAAAAAAAAAAAAAAAAAAA"}}
    assert (webpush.valid_subscription(sub) is not None) is ok


def _resolve_to(monkeypatch, address):
    import socket

    monkeypatch.setattr(
        webpush.socket, "getaddrinfo",
        lambda host, port, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))],
    )


@needs_crypto
def test_a_push_name_that_resolves_to_the_local_network_isnt_sent_to(tmp_path, monkeypatch):
    got = []
    push = webpush.WebPush(tmp_path / "web-push.json", post=lambda req: got.append(req) or 201)
    _, p256dh, auth = _browser_keys()
    push.subscribe({"endpoint": "https://push.attacker.example/x", "keys": {"p256dh": p256dh, "auth": auth}}, "d1")
    _resolve_to(monkeypatch, "192.168.1.1")
    assert push.send({"title": "t"}) == 0 and got == []
    assert len(push.subscriptions()) == 1  # kept: it may have been a passing answer
    _resolve_to(monkeypatch, "142.250.184.10")
    assert push.send({"title": "t"}) == 1
