"""`quark web`: device keys (pairing QR, revoke), push notices through ntfy, the API listing."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from quark import config, devices, webui
from quark.cli import build_parser
from tests.test_web_shared import emit, read_with_ids, scripted, start, wait_until  # noqa: F401
from tests.test_webui import PROXY, request, server  # noqa: F401 - fixtures


@pytest.fixture
def phone_ready(server, tmp_path, monkeypatch):
    """The server, with a proxy name and a web address to send the phone to."""
    home = tmp_path / "quark-home"
    home.mkdir()
    monkeypatch.setattr(config, "CONFIG_DIR", home)
    monkeypatch.setattr(config, "load_saved_config", lambda: {"web_url": f"https://{PROXY}:8444"})
    monkeypatch.setattr(server, "proxy_hosts", config.resolve_web_allow_hosts([PROXY]))
    return server


def local(srv):
    return {"Host": f"localhost:{srv.server_address[1]}"}


def pair_code(srv):
    _, res = request(srv, "POST", "/api/phone?client=a", headers=local(srv))
    assert res.status == 200
    found = json.loads(res.read())
    assert found["minutes"] == devices.PAIR_MINUTES
    return found["url"].split("?pair=")[1]


def phone_headers(srv, key=None, bearer=False):
    headers = {"Host": f"{PROXY}:8444", "User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 7) Chrome/131"}
    if key and bearer:
        headers["Authorization"] = f"Bearer {key}"
    elif key:
        headers["Cookie"] = f"{webui.COOKIE}_8444={key}"
    return headers


def pair(srv, code, **extra):
    _, res = request(srv, "POST", "/api/pair", body=json.dumps({"code": code, **extra}),
                     headers=phone_headers(srv), cookie=False)
    return res


def paired_key(srv):
    res = pair(srv, pair_code(srv))
    assert res.status == 200
    cookie = res.getheader("Set-Cookie")
    assert cookie.startswith(f"{webui.COOKIE}_8444=qd_") and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    body = json.loads(res.read())
    assert "key" not in body  # a browser's page never sees its key
    return cookie.split(";")[0].split("=", 1)[1], body["device"]


def test_the_qr_carries_a_one_time_code_not_the_token(phone_ready):
    code = pair_code(phone_ready)
    # The address the QR opens: a page that hands the code over from a script (a link preview
    # that only fetches it can't use it up), with nothing of ours in it.
    _, res = request(phone_ready, "GET", f"/?pair={code}", headers=phone_headers(phone_ready), cookie=False)
    page = res.read().decode()
    assert res.status == 200 and "/api/pair" in page and code not in page and "secret-token" not in page
    assert "script-src 'nonce-" in res.getheader("Content-Security-Policy") and res.getheader("Set-Cookie") is None
    res = pair(phone_ready, code)
    assert res.status == 200
    assert json.loads(res.read())["device"]["name"] == "Pixel 7"
    assert pair(phone_ready, code).status == 403  # once only
    assert pair(phone_ready, "made-up").status == 403


def test_a_pairing_code_expires(phone_ready, monkeypatch):
    code = pair_code(phone_ready)
    later = time.monotonic() + devices.PAIR_MINUTES * 60 + 1
    monkeypatch.setattr(devices.time, "monotonic", lambda: later)
    assert pair(phone_ready, code).status == 403


def test_a_page_without_the_cookie_offers_to_paste_a_pairing_link(phone_ready):
    # An app added to an iPhone's Home Screen has its own cookies, and the camera opens a QR in
    # Safari: the page it shows when signed out takes the QR's link pasted instead.
    _, res = request(phone_ready, "GET", "/", headers=phone_headers(phone_ready), cookie=False)
    page = res.read().decode()
    assert res.status == 401 and 'id="pf"' in page and "/api/pair" in page and "secret-token" not in page
    assert "frame-ancestors 'none'" in res.getheader("Content-Security-Policy")
    code = pair_code(phone_ready)
    assert pair(phone_ready, code).status == 200  # what the pasted link's code does, once


def test_a_device_key_signs_in_and_keeps_its_own_cookie(phone_ready):
    key, device = paired_key(phone_ready)
    _, res = request(phone_ready, "GET", "/", headers=phone_headers(phone_ready, key), cookie=False)
    assert res.status == 200 and key in res.getheader("Set-Cookie")  # its own key, not the token
    body = res.read().decode()
    assert "secret-token" not in body and '"phone": false' in body
    _, res = request(phone_ready, "GET", "/api/me", headers=phone_headers(phone_ready, key), cookie=False)
    assert json.loads(res.read()) == {"device": device, "computer": False, "name": socket.gethostname().split(".")[0]}
    # A device doesn't manage devices or make pairing codes.
    _, res = request(phone_ready, "GET", "/api/devices", headers=phone_headers(phone_ready, key), cookie=False)
    assert res.status == 403
    _, res = request(phone_ready, "POST", "/api/phone?client=p", headers=phone_headers(phone_ready, key), cookie=False)
    assert res.status == 403
    # The file keeps only hashes, readable by its owner only.
    saved = (phone_ready.devices.path).read_text()
    assert key not in saved and device["id"] in saved
    if os.name == "posix":
        assert phone_ready.devices.path.stat().st_mode & 0o777 == 0o600


def test_an_app_gets_its_key_and_uses_a_bearer_header(phone_ready):
    res = pair(phone_ready, pair_code(phone_ready), key=True, name="Quark for Android")
    found = json.loads(res.read())
    key = found["key"]
    assert found["device"]["name"] == "Quark for Android" and key.startswith("qd_")
    headers = phone_headers(phone_ready, key, bearer=True)
    _, res = request(phone_ready, "GET", "/api/state", headers=headers, cookie=False)
    assert res.status == 200 and json.loads(res.read())["api"] == webui.API_VERSION
    _, res = request(phone_ready, "GET", "/", headers=headers, cookie=False)
    assert res.status == 200 and res.getheader("Set-Cookie") is None
    headers["Authorization"] = "Bearer qd_wrong"
    _, res = request(phone_ready, "GET", "/api/state", headers=headers, cookie=False)
    assert res.status == 401


def test_revoking_a_device_signs_it_out_at_once_even_mid_stream(phone_ready, scripted, monkeypatch):
    key, device = paired_key(phone_ready)
    other, _ = paired_key(phone_ready)
    headers = phone_headers(phone_ready, key)
    _, res = request(phone_ready, "POST", "/api/start?client=p", body="{}", headers=headers, cookie=False)
    assert res.status == 204
    _, events = request(phone_ready, "GET", "/api/events?client=p", headers=headers, cookie=False)
    assert events.status == 200
    _, res = request(phone_ready, "GET", "/api/devices", headers=local(phone_ready))
    assert [d["id"] for d in json.loads(res.read())["devices"]][0] == device["id"]
    _, res = request(phone_ready, "POST", "/api/devices/revoke", body=json.dumps({"id": device["id"]}), headers=local(phone_ready))
    assert res.status == 200 and json.loads(res.read())["revoked"][0]["id"] == device["id"]
    revoked_at = time.monotonic()
    events.fp.read()  # the stream ends (it would wait forever otherwise: the test would time out)
    assert time.monotonic() - revoked_at < 2
    _, res = request(phone_ready, "GET", "/api/cores", headers=headers, cookie=False)
    assert res.status == 401
    _, res = request(phone_ready, "GET", "/api/cores", headers=phone_headers(phone_ready, other), cookie=False)
    assert res.status == 200  # the other device stays signed in


def test_quark_web_revoke_in_another_process_applies_to_the_running_server(phone_ready, capsys, monkeypatch):
    key, device = paired_key(phone_ready)
    monkeypatch.setattr(devices, "devices_path", lambda: phone_ready.devices.path)
    args = build_parser().parse_args(["web", "--devices"])
    assert webui.serve_web(args) == 0
    assert device["id"] in capsys.readouterr().out
    time.sleep(0.01)  # a file time that differs from the server's last read
    assert webui.serve_web(build_parser().parse_args(["web", "--revoke", device["id"]])) == 0
    _, res = request(phone_ready, "GET", "/api/cores", headers=phone_headers(phone_ready, key), cookie=False)
    assert res.status == 401
    assert webui.serve_web(build_parser().parse_args(["web", "--revoke", "nope"])) == 1


def test_cores_lists_what_is_running(server, scripted):
    core = start(server, "a")
    emit(server, "a", ("ready", {"session": "chat-1"}), ("approval_request", {"id": "x1", "question": "Spawn a side agent?", "detail": "review it\nmore"}))
    wait_until(lambda: core.busy)
    _, res = request(server, "GET", "/api/cores")
    (found,) = json.loads(res.read())["cores"]
    assert found == {
        "core": core.id, "workspace": core.workspace, "session": "chat-1", "busy": True,
        "approvals": 1, "waiting": "x1", "pages": 1, "running": True,
        "question": "Spawn a side agent? review it", "streams": 0,
    }


@pytest.mark.parametrize(
    "agent, name",
    [
        ("Mozilla/5.0 (Linux; Android 14; Pixel 7 Build/UQ1A) AppleWebKit Chrome/131 Mobile", "Pixel 7"),
        ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 Chrome/131 Mobile", "Android"),
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)", "iPhone"),
        ("Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Windows"),
        ("", "Device"),
    ],
)
def test_device_names(agent, name):
    assert devices.device_name(agent) == name


# -- push notices


class FakeNtfy(BaseHTTPRequestHandler):
    got: list[dict] = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        FakeNtfy.got.append({"path": self.path, "body": body, **{k: v for k, v in self.headers.items()}})
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def ntfy(phone_ready, monkeypatch):
    monkeypatch.setenv("LC_ALL", "C.UTF-8")  # English notices, whatever the computer speaks
    FakeNtfy.got = []
    fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeNtfy)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{fake.server_address[1]}/quark-topic"
    phone_ready.cores.notifier = webui.Notifier(url, "tk_secret", phone_ready.conversation_link)
    yield phone_ready
    fake.shutdown()
    fake.server_close()


def test_a_push_when_nobody_is_looking(ntfy, scripted, monkeypatch):
    monkeypatch.setattr(webui, "NOTIFY_GAP", 0.0)
    core = start(ntfy, "a")
    emit(ntfy, "a", ("ready", {"session": "chat-7"}), ("approval_request", {"id": "x1", "question": "Run?", "detail": "rm -rf secret"}))
    wait_until(lambda: len(FakeNtfy.got) == 1)
    (sent,) = FakeNtfy.got
    assert sent["path"] == "/quark-topic" and sent["Title"] == "Quark needs your OK" and sent["Priority"] == "high"
    assert sent["Authorization"] == "Bearer tk_secret"
    assert "rm -rf" not in json.dumps(sent) and "Run?" not in json.dumps(sent)  # nothing of the conversation
    click = sent["Click"]
    assert click.startswith(f"https://{PROXY}:8444/?") and "session=chat-7" in click and "sig=" in click
    query = dict(p.split("=", 1) for p in click.split("?", 1)[1].split("&"))
    from urllib.parse import unquote

    assert webui.link_is_signed("secret-token", {k: unquote(v) for k, v in query.items()})
    emit(ntfy, "a", ("turn_end", {"turn": "t", "error": "boom"}), ("turn_end", {"turn": "t", "cancelled": True}))
    emit(ntfy, "a", ("turn_end", {"turn": "t2", "text": "ok"}))
    wait_until(lambda: len(FakeNtfy.got) == 3)
    time.sleep(0.3)
    # each push goes out on its own thread, so the last two can arrive in either order
    assert FakeNtfy.got[0]["Title"] == "Quark needs your OK"
    assert sorted(g["Title"] for g in FakeNtfy.got[1:]) == ["Quark finished", "Quark stopped"]
    assert core.id


def test_ntfy_notices_go_in_the_language_of_the_page(ntfy, scripted, monkeypatch):
    from email.header import decode_header

    from tests.test_webui import request

    monkeypatch.setattr(webui, "NOTIFY_GAP", 0.0)
    saved = webui.config.SAVED_CONFIG_PATH
    real = {"web_url": webui.config.load_saved_config()["web_url"]}
    monkeypatch.setattr(webui.config, "load_saved_config", lambda: {**real, **(json.loads(saved.read_text()) if saved.is_file() else {})})
    _, res = request(ntfy, "POST", "/api/language", body=json.dumps({"lang": "xx"}))
    assert res.status == 400
    _, res = request(ntfy, "POST", "/api/language", body=json.dumps({"lang": "es"}))
    assert res.status == 200 and json.loads(saved.read_text())["web_language"] == "es"
    start(ntfy, "a")
    emit(ntfy, "a", ("ready", {"session": "chat-7"}), ("approval_request", {"id": "x1"}))
    wait_until(lambda: len(FakeNtfy.got) == 1)
    assert FakeNtfy.got[0]["Title"] == "Quark necesita tu permiso"
    assert FakeNtfy.got[0]["body"] == "Un paso espera tu permiso."
    request(ntfy, "POST", "/api/language", body=json.dumps({"lang": "ca"}))
    emit(ntfy, "a", ("approval_request", {"id": "x2"}))
    wait_until(lambda: len(FakeNtfy.got) == 2)
    title = FakeNtfy.got[1]["Title"]
    assert title.startswith("=?UTF-8?B?")  # not ASCII: RFC 2047, which ntfy reads
    ((raw, charset),) = decode_header(title)
    assert raw.decode(charset) == "Quark necessita el teu permís"


def test_ntfy_language_without_a_page_follows_the_computer(monkeypatch):
    monkeypatch.setenv("LC_ALL", "")
    monkeypatch.setenv("LC_MESSAGES", "")
    monkeypatch.setenv("LANG", "ca_ES.UTF-8")
    assert webui.notice_language() == "ca"
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    assert webui.notice_language() == "en"
    webui.config.SAVED_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    webui.config.SAVED_CONFIG_PATH.write_text("{not json")
    assert webui.remember_language("es") and webui.config.SAVED_CONFIG_PATH.read_text() == "{not json"


def test_no_push_while_a_page_shows_it_and_one_once_it_is_hidden(ntfy, scripted, monkeypatch):
    monkeypatch.setattr(webui, "NOTIFY_GAP", 0.0)
    start(ntfy, "a")
    _, events = request(ntfy, "GET", "/api/events?client=a")
    emit(ntfy, "a", ("approval_request", {"id": "x1"}))
    read_with_ids(events, 1)
    time.sleep(0.3)
    assert FakeNtfy.got == []  # on screen: no push
    _, res = request(ntfy, "POST", "/api/visible?client=a", body=json.dumps({"visible": False}))
    assert res.status == 204
    emit(ntfy, "a", ("turn_end", {"turn": "t"}))
    wait_until(lambda: len(FakeNtfy.got) == 1)
    _, res = request(ntfy, "POST", "/api/visible?client=a", body=json.dumps({"visible": "no"}))
    assert res.status == 400


def test_pushes_of_one_kind_are_spaced_out(ntfy, scripted):
    start(ntfy, "a")
    emit(ntfy, "a", ("approval_request", {"id": "1"}), ("approval_request", {"id": "2"}))
    wait_until(lambda: len(FakeNtfy.got) == 1)
    time.sleep(0.3)
    assert len(FakeNtfy.got) == 1


def test_notify_setting(tmp_path, monkeypatch):
    saved = {}
    monkeypatch.setattr(config, "load_saved_config", lambda: dict(saved))
    monkeypatch.setattr(config, "save_config", lambda data: (saved.clear(), saved.update(data)))
    text = webui.set_notify("new")
    assert saved["web_notify"].startswith("https://ntfy.sh/quark-") and saved["web_notify"].split("/")[-1] in text
    assert webui.notify_settings() == (saved["web_notify"], None)
    webui.set_notify("https://ntfy.example.com/mine")
    assert "Use another server" in webui.set_notify("https://ntfy.example.com/mine")
    with pytest.raises(ValueError):
        webui.set_notify("ftp://x/y")
    webui.set_notify("off")
    assert "web_notify" not in saved and webui.notify_settings() == (None, None)


def test_leaving_with_a_permission_waiting_pushes_after_a_grace(ntfy, scripted, monkeypatch):
    monkeypatch.setattr(webui, "LEFT_GRACE", 0.3)
    start(ntfy, "a")
    _, events = request(ntfy, "GET", "/api/events?client=a")
    emit(ntfy, "a", ("approval_request", {"id": "x1"}))
    read_with_ids(events, 1)
    time.sleep(0.2)
    assert FakeNtfy.got == []  # asked while on screen
    request(ntfy, "POST", "/api/visible?client=a", body=json.dumps({"visible": False}))
    wait_until(lambda: len(FakeNtfy.got) == 1)
    assert FakeNtfy.got[0]["Title"] == "Quark needs your OK"


def test_back_on_screen_within_the_grace_no_push(ntfy, scripted, monkeypatch):
    monkeypatch.setattr(webui, "LEFT_GRACE", 0.5)
    start(ntfy, "a")
    _, events = request(ntfy, "GET", "/api/events?client=a")
    emit(ntfy, "a", ("approval_request", {"id": "x1"}))
    read_with_ids(events, 1)
    request(ntfy, "POST", "/api/visible?client=a", body=json.dumps({"visible": False}))
    request(ntfy, "POST", "/api/visible?client=a", body=json.dumps({"visible": True}))  # a quick look away
    time.sleep(1)
    assert FakeNtfy.got == []


def test_quark_web_pair_prints_a_link_from_the_running_server(phone_ready, capsys, monkeypatch):
    monkeypatch.setattr(webui, "read_token", lambda: "secret-token")
    assert webui.print_pairing_link(phone_ready.server_address[1]) == 0
    url = capsys.readouterr().out.strip()
    assert url.startswith(f"https://{PROXY}:8444/?pair=")
    assert pair(phone_ready, url.split("?pair=")[1]).status == 200
    monkeypatch.setattr(webui, "read_token", lambda: "wrong-token")
    assert webui.print_pairing_link(phone_ready.server_address[1]) == 1


def test_pairing_link_is_drawn_as_a_qr_only_on_a_terminal():
    """`quark web --pair` on a server (ssh, docker compose exec): the QR in the terminal."""
    import io

    pytest.importorskip("segno")

    class Tty(io.StringIO):
        def isatty(self):
            return True

    shown = Tty()
    assert webui.print_qr("quark://relay?url=wss%3A%2F%2Fr.example&pair=X", shown)
    assert "\u2588" in shown.getvalue() and len(shown.getvalue().splitlines()) > 15
    piped = io.StringIO()  # a script reading the link: no QR
    assert not webui.print_qr("https://example/?pair=X", piped) and piped.getvalue() == ""


def _declared_body(srv, path, length, headers):
    """A POST that only announces a body of `length` bytes: the answer must come without it."""
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
    conn.putrequest("POST", path, skip_host=True)
    for name, value in {**headers, "Content-Length": str(length), "Content-Type": "application/json"}.items():
        conn.putheader(name, value)
    conn.endheaders()
    return conn.getresponse()


def test_a_stranger_cant_make_the_server_read_a_large_body(phone_ready):
    big = webui.PUBLIC_BODY + 1
    for path, headers in (
        ("/api/pair", phone_headers(phone_ready)),  # not signed in
        ("/api/start?client=a", {"Host": "evil.example"}),  # foreign Host
        ("/api/start?client=a", {**local(phone_ready), "Cookie": f"{webui.COOKIE}=wrong"}),
    ):
        res = _declared_body(phone_ready, path, big, headers)  # never sent: answered at once
        assert res.status == 413, path
    # Signed in, a large body (pasted images) is still read.
    cookie = f"{webui.COOKIE}_{phone_ready.server_address[1]}=secret-token"
    with pytest.raises(TimeoutError):  # it waits for the body, which we never send
        _declared_body(phone_ready, "/api/start?client=a", big, {**local(phone_ready), "Cookie": cookie})


def test_a_device_unused_for_long_is_signed_out(tmp_path, monkeypatch):
    store = devices.Devices(tmp_path / "web-devices.json", idle_days=90)
    old, old_key = store.add("Old phone")
    new, new_key = store.add("New phone")
    data = json.loads((tmp_path / "web-devices.json").read_text())
    for item in data["devices"]:
        if item["id"] == old["id"]:
            item["last_used"] = int(time.time()) - 91 * 86400
    (tmp_path / "web-devices.json").write_text(json.dumps(data))
    assert store.match(old_key) is None  # expired: refused, and gone from the file
    assert store.match(new_key)["id"] == new["id"]
    assert [d["id"] for d in store.list()] == [new["id"]]
    assert old["id"] not in (tmp_path / "web-devices.json").read_text()
    # 0 keeps them forever; the default comes from "web_device_days".
    assert devices.Devices(tmp_path / "x.json", idle_days=0)._expired({"last_used": 0}, time.time()) is False
    monkeypatch.setattr(config, "load_saved_config", lambda: {"web_device_days": 30})
    assert devices.configured_idle_days() == 30
    monkeypatch.setattr(config, "load_saved_config", lambda: {})
    assert devices.configured_idle_days() == devices.IDLE_DAYS


def test_an_ntfy_notice_names_nothing_unless_asked(phone_ready, scripted, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    monkeypatch.setattr(webui, "NOTIFY_GAP", 0.0)
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    FakeNtfy.got = []
    fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeNtfy)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{fake.server_address[1]}/quark-topic"
    phone_ready.cores.notifier = webui.Notifier(url, None, phone_ready.notice_link)
    try:
        core = start(phone_ready, "a")
        emit(phone_ready, "a", ("ready", {"session": "secret-project-plan"}), ("approval_request", {"id": "x1"}))
        wait_until(lambda: len(FakeNtfy.got) == 1)
        sent = FakeNtfy.got[0]
        folder = os.path.basename(core.workspace)
        assert sent["body"] == "Quark is waiting for your OK." or folder not in sent["body"]
        assert "secret-project-plan" not in json.dumps(sent) and folder not in sent["Click"]
        click = urlsplit(sent["Click"])
        assert set(parse_qs(click.query)) == {"n"}
        path = f"/?{click.query}"
        # Someone who only read the topic gets nothing from the link.
        _, res = request(phone_ready, "GET", path, headers=phone_headers(phone_ready), cookie=False)
        body = res.read().decode()
        assert res.status == 401 and "secret-project-plan" not in body
        # The signed-in phone is sent to the conversation.
        key, _ = paired_key(phone_ready)
        _, res = request(phone_ready, "GET", path, headers=phone_headers(phone_ready, key))
        assert res.status == 303 and "session=secret-project-plan" in res.getheader("Location")
        _, res = request(phone_ready, "GET", "/?n=made-up", headers=phone_headers(phone_ready, key))
        assert res.status == 303 and res.getheader("Location") == "/"
        # Asked for: names and the full link.
        monkeypatch.setattr(webui, "notify_names", lambda: True)
        emit(phone_ready, "a", ("turn_end", {"turn": "t", "text": "ok"}))
        wait_until(lambda: len(FakeNtfy.got) == 2)
        assert "session=secret-project-plan" in FakeNtfy.got[1]["Click"]
    finally:
        fake.shutdown()
        fake.server_close()


def test_a_phone_can_give_back_its_own_key_but_no_other(phone_ready):
    key, device = paired_key(phone_ready)
    other, other_device = paired_key(phone_ready)
    headers = phone_headers(phone_ready, key)
    _, res = request(phone_ready, "POST", "/api/devices/revoke", body=json.dumps({"id": other_device["id"]}), headers=headers, cookie=False)
    assert res.status == 403
    _, res = request(phone_ready, "POST", "/api/devices/revoke", body=json.dumps({"id": device["id"]}), headers=headers, cookie=False)
    assert res.status == 200 and json.loads(res.read())["revoked"][0]["id"] == device["id"]
    _, res = request(phone_ready, "GET", "/api/me", headers=headers, cookie=False)
    assert res.status == 401
    _, res = request(phone_ready, "GET", "/api/me", headers=phone_headers(phone_ready, other), cookie=False)
    assert res.status == 200


class _FakeRelay:
    def link(self, code):
        from quark.relay import make_link

        return make_link("wss://relay.example", "room1", "pin1", code)


def test_with_the_relay_on_the_qr_is_the_relay_s_and_each_link_says_what_it_is(phone_ready, capsys, monkeypatch):
    """A phone with Tailscale off can't reach the Tailscale address: the QR carries the relay's
    link, and the Tailscale one stays for the browser."""
    monkeypatch.setattr(phone_ready, "relay", _FakeRelay())
    _, res = request(phone_ready, "POST", "/api/phone?client=a", headers=local(phone_ready))
    link = json.loads(res.read())
    assert link["url"] == link["relay"] and link["relay"].startswith("quark://relay?")
    assert link["direct"].startswith(f"https://{PROXY}:8444/?pair=")

    monkeypatch.setattr(webui, "read_token", lambda: "secret-token")
    shown = []
    monkeypatch.setattr(webui, "print_qr", lambda text, out=None, title=None: shown.append(text) or True)
    assert webui.print_pairing_link(phone_ready.server_address[1]) == 0
    out, err = capsys.readouterr()
    direct, relay_link = out.split()  # scripts read the direct one first (android/scripts/e2e.sh)
    assert relay_link.startswith("quark://relay?") and direct.startswith(f"https://{PROXY}:8444/?pair=")
    assert "relay, with the Quark app (no Tailscale needed)" in err and "needs Tailscale on in the phone" in err
    assert shown == [relay_link]


def test_without_segno_the_terminal_says_what_to_install(monkeypatch):
    import io
    import sys

    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setitem(sys.modules, "segno", None)  # import segno -> ImportError
    out = Tty()
    assert not webui.print_qr("quark://relay?pair=X", out)
    assert "pipx inject quark-ai segno" in out.getvalue()
