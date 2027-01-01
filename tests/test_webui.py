"""`quark web`: token/cookie auth, host and origin checks, and the per-page core relay."""

from __future__ import annotations

import http.client
import json
import os
import sys
import textwrap
import threading
import time

import pytest

from quark import config, devices, webpush, webui
from quark.cli import build_parser

FAKE_CORE = textwrap.dedent(
    """
    import json, os, sys
    print(json.dumps({"event": "ready", "data": {"args": os.environ.get("QUARK_WEB_CORE_ARGS")}}), flush=True)
    for line in sys.stdin:
        msg = json.loads(line)
        print(json.dumps({"id": msg["id"], "result": {"echo": msg["params"]}}), flush=True)
    """
)


@pytest.fixture
def server(tmp_path, monkeypatch):
    script = tmp_path / "fake_core.py"
    script.write_text(FAKE_CORE)
    # The fake core ignores the trailing "serve" argument.
    monkeypatch.setenv("QUARK_CORE_COMMAND", f"{sys.executable} {script}")
    # Device keys and push settings of this test, never the real ~/.quark ones.
    monkeypatch.setattr(devices, "devices_path", lambda: tmp_path / "web-devices.json")
    monkeypatch.setattr(webui, "notify_settings", lambda: (None, None))
    monkeypatch.setattr(webpush, "push_path", lambda: tmp_path / "web-push.json")
    args = build_parser().parse_args(["--model", "m1", "web", "--port", "0"])
    srv = webui.WebServer(("127.0.0.1", 0), args, "secret-token", str(tmp_path))
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.cores.stop_all()
    srv.server_close()


def request(srv, method, path, body=None, headers=None, cookie=True):
    port = srv.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    hdrs = {"Host": f"127.0.0.1:{port}"}
    hdrs.update(headers or {})
    if cookie and "Cookie" not in hdrs:
        # The cookie's name carries the port of the Host the browser used.
        suffix = hdrs["Host"].rpartition(":")[2]
        hdrs["Cookie"] = f"{webui.COOKIE}{'_' + suffix if suffix.isdigit() else ''}=secret-token"
    conn.request(method, path, body=body, headers=hdrs)
    return conn, conn.getresponse()


def test_requests_need_the_token(server):
    _, res = request(server, "GET", "/", cookie=False)
    assert res.status == 401
    _, res = request(server, "POST", "/api/start?client=a", body="{}", cookie=False)
    assert res.status == 401
    _, res = request(server, "GET", "/?token=wrong", cookie=False)
    assert res.status == 403


def test_a_page_without_the_cookie_asks_again_once(server):
    _, res = request(server, "GET", "/", cookie=False)
    body = res.read().decode()
    assert res.status == 401 and res.getheader("Content-Type").startswith("text/html")
    assert "location.replace(location.href)" in body and "access token" in body
    assert "secret-token" not in body
    _, res = request(server, "GET", "/api/events?client=a", cookie=False)
    assert res.status == 401 and res.getheader("Content-Type").startswith("text/plain")


def test_a_link_from_another_site_that_picks_folder_or_session_needs_a_click(server):
    # The cookie is Strict, so a link from another site arrives without it. Asking again by
    # itself would let that site open Quark signed in, on a folder and session of its choice.
    _, res = request(server, "GET", "/?workspace=/tmp/evil&session=x%3Cb%3E", cookie=False)
    body = res.read().decode()
    assert res.status == 401
    assert "location.replace(location.href)" not in body.split("onclick", 1)[0]
    assert "/tmp/evil" in body and "x&lt;b&gt;" in body and "x<b>" not in body
    assert "secret-token" not in body
    assert res.getheader("X-Frame-Options") == "DENY"
    assert "frame-ancestors 'none'" in res.getheader("Content-Security-Policy")


def test_a_signed_link_goes_on_by_itself(server):
    params = webui.sign_link("secret-token", {"workspace": "/w", "session": "s"})
    path = "/?" + webui.urlencode(params)
    _, res = request(server, "GET", path, cookie=False)
    assert "location.replace(location.href)" in res.read().decode()
    for forged in (
        dict(params, session="other"),  # signed for another session
        dict(params, sig="A" * len(params["sig"])),
        dict(params, exp=str(int(params["exp"]) + 1)),
        webui.sign_link("another-token", {"workspace": "/w", "session": "s"}),
        webui.sign_link("secret-token", {"workspace": "/w", "session": "s"}, now=0),  # expired
    ):
        _, res = request(server, "GET", "/?" + webui.urlencode(forged), cookie=False)
        assert "/w" in res.read().decode().split("<script>", 1)[0]  # the click page


def test_token_url_sets_a_strict_cookie_and_redirects(server):
    _, res = request(server, "GET", "/?token=secret-token&workspace=x", cookie=False)
    assert res.status == 303
    location = res.getheader("Location")
    assert location.startswith("/?workspace=x&") and "secret-token" not in location
    # Signed: the browser drops the Strict cookie on this redirect (the QR opened it from
    # another app), and the page that asks again goes on by itself only for signed links.
    _, again = request(server, "GET", location, cookie=False)
    assert "location.replace(location.href)" in again.read().decode()
    cookie = res.getheader("Set-Cookie")
    assert "secret-token" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert cookie.startswith(f"{webui.COOKIE}_{server.server_address[1]}=")


def test_the_cookie_outlives_the_browser_and_each_visit_renews_it(server):
    # A phone closes the browser by itself: a cookie without Max-Age is gone with it.
    lasting = f"Max-Age={webui.COOKIE_DAYS * 86400};"
    _, res = request(server, "GET", "/?token=secret-token", cookie=False)
    assert lasting in res.getheader("Set-Cookie")
    _, res = request(server, "GET", "/")
    renewed = res.getheader("Set-Cookie")
    assert res.status == 200 and lasting in renewed and "HttpOnly" in renewed and "SameSite=Strict" in renewed
    _, res = request(server, "GET", "/", cookie=False)  # nobody gets one without the token
    assert res.status == 401 and res.getheader("Set-Cookie") is None


def test_a_cookie_from_another_port_does_not_log_in(server):
    # Same name, other port (cookies ignore ports): a cookie another service set isn't Quark's.
    port = server.server_address[1]
    _, res = request(server, "GET", "/api/events?client=a", cookie=False,
                     headers={"Cookie": f"{webui.COOKIE}_{port + 1}=secret-token"})
    assert res.status == 401
    _, res = request(server, "GET", "/api/events?client=a", cookie=False,
                     headers={"Cookie": f"{webui.COOKIE}=secret-token"})
    assert res.status == 401


def test_index_carries_the_boot_data(server):
    _, res = request(server, "GET", "/")
    assert res.status == 200
    body = res.read().decode()
    assert "window.__QUARK_WEB__" in body
    assert json.dumps(server.workspace)[1:-1] in body


def test_the_app_page_loads_nothing_from_other_sites(server):
    """A Markdown image the model writes must not reach another server (it could carry secrets)."""
    import re

    _, res = request(server, "GET", "/")
    body = res.read().decode()
    policy = res.getheader("Content-Security-Policy") or ""
    assert "img-src 'self' data: blob:;" in policy and "connect-src 'self'" in policy
    assert "frame-ancestors 'none'" in policy and res.getheader("X-Frame-Options") == "DENY"
    nonce = re.search(r"'nonce-([^']+)'", policy).group(1)
    assert f'<script nonce="{nonce}">window.__QUARK_WEB__' in body  # the boot script may still run
    _, again = request(server, "GET", "/")
    again.read()
    assert nonce not in (again.getheader("Content-Security-Policy") or "")  # a new one each time


def test_static_files_stay_inside_the_ui_folder(server):
    _, res = request(server, "GET", "/../webui.py")
    assert res.status == 404
    _, res = request(server, "GET", "/assets/%2e%2e/%2e%2e/webui.py")
    assert res.status == 404


def test_foreign_host_and_origin_are_refused(server):
    _, res = request(server, "GET", "/", headers={"Host": "evil.example:80"})
    assert res.status == 403
    _, res = request(
        server, "POST", "/api/start?client=a", body="{}", headers={"Origin": "http://evil.example"}
    )
    assert res.status == 403


PROXY = "pc.tailnet.example"


@pytest.fixture
def proxied(server, monkeypatch):
    """The same server, told to trust the name of a proxy in front of it."""
    monkeypatch.setattr(server, "proxy_hosts", config.resolve_web_allow_hosts([PROXY.upper()]))
    return server


def test_the_phone_link_is_only_for_the_computer_itself(proxied, tmp_path, monkeypatch):
    home = tmp_path / "quark-home"
    home.mkdir()
    monkeypatch.setattr(config, "CONFIG_DIR", home)
    monkeypatch.setattr(config, "load_saved_config", lambda: {})
    port = proxied.server_address[1]

    def ask(**kwargs):
        _, res = request(proxied, "POST", "/api/phone?client=a", **kwargs)
        return res.status, res.read().decode()

    def boot(host):
        _, res = request(proxied, "GET", "/", headers={"Host": host})
        return '"phone": true' in res.read().decode()

    assert ask()[0] == 403 and not boot(f"localhost:{port}")  # no address to send the phone to
    (home / "telegram.json").write_text(json.dumps({"web_url": f"https://{PROXY}:8444"}))
    for host in (f"localhost:{port}", f"127.0.0.1:{port}"):
        status, body = ask(headers={"Host": host})
        url = json.loads(body)["url"]
        assert status == 200 and url.startswith(f"https://{PROXY}:8444/?pair=") and "secret-token" not in url
        assert boot(host)
    assert not boot(f"{PROXY}:8444")
    for kwargs in (
        {"cookie": False},
        {"headers": {"Host": f"{PROXY}:8444"}},
        {"headers": {"X-Forwarded-For": "100.64.0.9"}},  # a proxy that rewrites the Host
        {"headers": {"Tailscale-User-Login": "someone"}},
        {"headers": {"Origin": "http://localhost:9999"}},
        {"headers": {"Origin": "https://evil.example"}},
    ):
        status, body = ask(**kwargs)
        assert status in (401, 403) and "secret-token" not in body
    (home / "telegram.json").write_text(json.dumps({"web_url": "https://elsewhere.example/"}))
    assert ask()[0] == 403  # a name we don't answer to doesn't get the token


def test_nothing_answers_through_tailscale_funnel_but_a_webhook(proxied):
    # Funnel is turned on per port: `tailscale serve` on a port that Funnel already publishes
    # (a Raspberry Pi with other public services) would put quark web on the internet.
    # Tailscale marks those requests, so they are refused even with the right token.
    funnel = {"Host": f"{PROXY}:443", "Tailscale-Funnel-Request": "?1", "X-Forwarded-For": "203.0.113.7"}
    for method, path in (("GET", "/"), ("GET", "/api/state"), ("GET", "/api/events?client=a"), ("POST", "/api/pair"),
                         ("POST", "/api/stop?client=a"), ("HEAD", "/")):
        _, res = request(proxied, method, path, headers=funnel, body="{}" if method == "POST" else None)
        assert res.status == 403, (method, path)
    _, res = request(proxied, "GET", "/", headers={"Host": f"{PROXY}:443", "Tailscale-User-Login": "me"})
    assert res.status == 200  # the same proxy name from inside the tailnet still works
    _, res = request(proxied, "POST", "/api/hook/nope", headers=funnel, body="{}", cookie=False)
    assert res.status != 403  # a webhook is still reached, and checks its own secret


@pytest.mark.parametrize("host", [PROXY, f"{PROXY}:8444"])
def test_a_proxy_name_is_refused_unless_configured(server, host):
    _, res = request(server, "GET", "/", headers={"Host": host})
    assert res.status == 403
    _, res = request(
        server, "POST", "/api/stop?client=a", headers={"Host": host, "Origin": f"https://{host}"}
    )
    assert res.status == 403


@pytest.mark.parametrize("host", [PROXY, f"{PROXY}:8444", f"{PROXY.title()}:8444"])
def test_a_configured_proxy_name_works_with_and_without_port(proxied, host):
    _, res = request(proxied, "GET", "/", headers={"Host": host})
    assert res.status == 200
    _, res = request(
        proxied, "POST", "/api/stop?client=a", headers={"Host": host, "Origin": f"https://{host}"}
    )
    assert res.status == 204
    _, res = request(proxied, "GET", "/", headers={"Host": host}, cookie=False)
    assert res.status == 401  # the token is still needed


@pytest.mark.parametrize(
    "host",
    ["evil.example", "evil.example:8444", f"{PROXY}.evil.example", f"x.{PROXY}", f"{PROXY}:80@evil.example", f"{PROXY}:"],
)
def test_other_names_stay_refused_with_a_proxy_configured(proxied, host):
    _, res = request(proxied, "GET", "/", headers={"Host": host})
    assert res.status == 403


@pytest.mark.parametrize("origin", ["https://evil.example", f"https://{PROXY}:9999", "null"])
def test_other_origins_cannot_post_through_the_proxy(proxied, origin):
    _, res = request(
        proxied, "POST", "/api/stop?client=a", headers={"Host": f"{PROXY}:8444", "Origin": origin}
    )
    assert res.status == 403


def test_allowed_hosts_come_from_the_flag_and_the_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SAVED_CONFIG_PATH", tmp_path / "config.json")
    assert config.resolve_web_allow_hosts() == frozenset()
    (tmp_path / "config.json").write_text(json.dumps({"web_allow_hosts": ["One.example"]}))
    args = build_parser().parse_args(["web", "--allow-host", "two.example", "--allow-host", "three.example"])
    srv = webui.WebServer(("127.0.0.1", 0), args, "secret-token", str(tmp_path))
    srv.server_close()
    assert srv.proxy_hosts == {"one.example", "two.example", "three.example"}


@pytest.mark.parametrize("bad", ["*", "*.example", "", "https://pc.example", "pc.example:8444", "pc.example/x", None])
def test_invalid_allowed_hosts_are_rejected(bad):
    with pytest.raises(ValueError, match="Invalid allowed host"):
        config.resolve_web_allow_hosts([bad])


def read_events(res, count):
    events = []
    kind = None
    while len(events) < count:
        line = res.fp.readline().decode().rstrip("\n")
        if line.startswith("event: "):
            kind = line[7:]
        elif line.startswith("data: "):
            events.append((kind, line[6:]))
    return events


def test_each_page_gets_its_own_core(server, tmp_path):
    _, res = request(server, "POST", "/api/start?client=a", body=json.dumps({"workspace": str(tmp_path)}))
    assert res.status == 204
    conn, events = request(server, "GET", "/api/events?client=a")
    assert events.status == 200
    (kind, data), = read_events(events, 1)
    assert kind == "line"
    forwarded = json.loads(json.loads(data)["data"]["args"])
    assert forwarded["model"] == "m1"
    assert forwarded["command"] == "serve"
    assert forwarded["workspace"] == str(tmp_path.resolve())
    assert "port" not in forwarded

    line = json.dumps({"id": 1, "method": "status", "params": {"x": 1}})
    _, res = request(server, "POST", "/api/send?client=a", body=line, headers={"Origin": f"http://127.0.0.1:{server.server_address[1]}"})
    assert res.status == 204
    (kind, data), = read_events(events, 1)
    assert json.loads(data) == {"id": 1, "result": {"echo": {"x": 1}}}

    _, res = request(server, "POST", "/api/send?client=b", body=line)
    assert res.status == 409  # page b never started a core
    assert server.cores.get("b") is None

    core = server.cores.get("a")
    _, res = request(server, "POST", "/api/stop?client=a")
    assert res.status == 204
    core.process.wait(timeout=5)
    assert server.cores.get("a") is None
    conn.close()


def test_start_rejects_a_missing_folder(server, tmp_path):
    _, res = request(server, "POST", "/api/start?client=a", body=json.dumps({"workspace": str(tmp_path / "nope")}))
    assert res.status == 400


def test_child_args_are_consumed_once(monkeypatch):
    monkeypatch.setenv(webui.CHILD_ENV, json.dumps({"command": "serve", "model": "m"}))
    args = webui.child_args()
    assert args.command == "serve" and args.model == "m"
    assert webui.CHILD_ENV not in os.environ  # the agent's shell commands don't inherit it
    assert webui.child_args() is None


def test_cli_accepts_web_and_serve_web():
    args = build_parser().parse_args(["--model", "x", "web"])
    assert args.command == "web" and args.port == 8765 and args.host == "127.0.0.1"
    args = build_parser().parse_args(["serve", "--web", "--port", "9000"])
    assert args.web and args.port == 9000


def test_orphaned_cores_are_reaped(server, tmp_path, monkeypatch):
    monkeypatch.setattr(webui, "ORPHAN_GRACE", 0.0)
    _, res = request(server, "POST", "/api/start?client=z", body="{}")
    assert res.status == 204
    core = server.cores.get("z")
    core.last_seen -= 100
    deadline = time.monotonic() + 10
    while server.cores.get("z") is not None and time.monotonic() < deadline:
        time.sleep(0.2)
    assert server.cores.get("z") is None


def test_refused_posts_still_consume_their_body(server):
    """A refused request's body must not be read as the next request on a kept-alive connection."""
    port = server.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    body = json.dumps({"workspace": "/somewhere"})
    for _ in range(2):
        conn.request(
            "POST",
            "/api/start?client=a",
            body=body,
            headers={"Host": f"127.0.0.1:{port}", "Cookie": f"{webui.COOKIE}_{port}=stale"},
        )
        res = conn.getresponse()
        assert res.status == 401
        assert b"token changed" in res.read()
    conn.close()


def test_the_token_survives_a_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(webui.config, "CONFIG_DIR", tmp_path)
    first = webui._saved_token()
    assert len(first) >= 32
    assert webui._saved_token() == first
    if os.name == "posix":
        assert (tmp_path / "web-token").stat().st_mode & 0o777 == 0o600


def test_non_ascii_token_or_cookie_gets_an_answer_not_a_dropped_connection(server):
    port = server.server_address[1]
    _, res = request(server, "GET", "/?token=" + "%C3%B1%C3%B1", cookie=False)
    assert res.status == 403
    _, res = request(server, "GET", "/api/events?client=a", cookie=False,
                     headers={"Cookie": f"{webui.COOKIE}_{port}=ñ".encode("utf-8").decode("latin-1")})
    assert res.status == 401


@pytest.mark.parametrize("body", ["[]", '"x"', "5", '{"workspace": 5}', '{"workspace": []}', "{not json"])
def test_start_with_a_bad_body_is_a_400(server, body):
    _, res = request(server, "POST", "/api/start?client=a", body=body)
    assert res.status == 400


def test_state_says_whether_a_page_is_working(server, tmp_path, monkeypatch):
    script = tmp_path / "working_core.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    print(json.dumps({'event': json.loads(line)['method'], 'data': {'text': 'x'}}), flush=True)\n"
    )
    monkeypatch.setenv("QUARK_CORE_COMMAND", f"{sys.executable} {script}")

    def state():
        _, res = request(server, "GET", "/api/state")
        assert res.status == 200
        found = json.loads(res.read())
        assert found.pop("api") == webui.API_VERSION and found.pop("version")
        return found

    def wait_for(busy):
        deadline = time.monotonic() + 5
        while state()["busy"] is not busy and time.monotonic() < deadline:
            time.sleep(0.02)
        assert state() == {"pages": 1, "busy": busy}

    assert request(server, "GET", "/api/state", cookie=False)[1].status == 401
    assert state() == {"pages": 0, "busy": False}
    request(server, "POST", "/api/start?client=a", body="{}")
    for event, busy in (("turn_start", True), ("turn_end", False), ("job_start", True), ("job_end", False), ("turn_start", True)):
        request(server, "POST", "/api/send?client=a", body=json.dumps({"method": event}))
        wait_for(busy)
    server.cores.get("a").process.kill()  # a core that died isn't working any more
    wait_for(False)


def test_idle_exit_waits_for_the_last_page(server, monkeypatch):
    assert build_parser().parse_args(["web"]).idle_exit is None
    assert build_parser().parse_args(["web", "--idle-exit", "30"]).idle_exit == 30
    stopped = threading.Event()
    monkeypatch.setattr(server, "shutdown", stopped.set)
    request(server, "POST", "/api/start?client=a", body="{}")
    threading.Thread(target=webui._exit_when_idle, args=(server, 0.2 / 60, 0.02), daemon=True).start()
    assert not stopped.wait(0.6)
    server.cores.stop("a")
    assert stopped.wait(5)
    monkeypatch.undo()  # the fixture shuts the real server down


def test_cores_run_this_quark_and_not_one_in_the_current_folder(tmp_path, monkeypatch):
    import subprocess

    from quark import __version__
    from quark.webui import core_command

    monkeypatch.delenv("QUARK_CORE_COMMAND", raising=False)
    (tmp_path / "quark").mkdir()
    (tmp_path / "quark" / "__init__.py").write_text("raise SystemExit('the wrong quark')")
    result = subprocess.run([*core_command(), "--version"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert __version__ in result.stdout


def test_head_on_the_event_stream_is_refused(server):
    _, res = request(server, "HEAD", "/api/events?client=a")
    assert res.status == 405


def test_the_cookie_is_secure_behind_an_https_proxy(server):
    _, res = request(server, "GET", "/?token=secret-token", cookie=False, headers={"X-Forwarded-Proto": "https"})
    assert "; Secure" in res.getheader("Set-Cookie")
    _, res = request(server, "GET", "/?token=secret-token", cookie=False)
    assert "Secure" not in res.getheader("Set-Cookie")


def test_new_token_replaces_the_saved_one(tmp_path, monkeypatch):
    monkeypatch.setattr(webui.config, "CONFIG_DIR", tmp_path)
    first = webui._saved_token()
    assert webui._saved_token() == first
    second = webui._saved_token(new=True)
    assert second != first and webui._saved_token() == second == webui.read_token()


def test_the_update_endpoint_says_what_is_known_and_refuses_new_tasks_while_updating(server, monkeypatch):
    from quark import updates

    monkeypatch.setattr(updates, "fetch_latest", lambda source, timeout: "99.0.0")
    conn, res = request(server, "GET", "/api/update?check=1")
    status = json.loads(res.read())
    assert res.status == 200 and status["available"] and status["latest"] == "99.0.0"
    assert status["state"] == "idle" and "method" in status and "automatic" in status
    _, res = request(server, "POST", "/api/update", body="{}")
    assert res.status == 400
    server.updates.state = "installing"
    _, res = request(server, "POST", "/api/send?client=c1", body="{}")
    assert res.status == 503
    server.updates.state = "idle"
    _, res = request(server, "GET", "/api/update", cookie=False)
    assert res.status == 401


# --- Download button on a file Quark wrote (GET /api/file)


def _started(server, tmp_path, client="a"):
    _, res = request(server, "POST", f"/api/start?client={client}", body=json.dumps({"workspace": str(tmp_path)}))
    assert res.status == 204


def test_a_file_of_the_folder_downloads_as_an_attachment(server, tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "comparativa año.md").write_text("# hola\n", encoding="utf-8")
    _started(server, tmp_path)
    _, res = request(server, "GET", "/api/file?client=a&path=docs%2Fcomparativa%20a%C3%B1o.md&check=1")
    assert res.status == 200
    assert json.loads(res.read()) == {"name": "comparativa año.md", "size": 7, "opens": True}
    absolute = str(tmp_path / "docs" / "comparativa año.md")
    from urllib.parse import quote

    _, res = request(server, "GET", f"/api/file?client=a&path={quote(absolute)}")
    assert res.status == 200
    assert res.read() == b"# hola\n"
    assert res.getheader("Content-Type") == "application/octet-stream"
    assert res.getheader("Content-Disposition") == (
        "attachment; filename=\"comparativa a_o.md\"; filename*=UTF-8''comparativa%20a%C3%B1o.md"
    )
    assert "sandbox" in res.getheader("Content-Security-Policy")


def test_downloads_stay_inside_the_folder(server, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "secret.txt").write_text("no")
    (work / ".git").mkdir()
    (work / ".git" / "config").write_text("[core]")
    (work / "sub").mkdir()
    link = work / "out.txt"
    try:
        link.symlink_to(tmp_path / "secret.txt")
    except OSError:
        link = None
    _started(server, work)
    from urllib.parse import quote

    for path, status in [
        ("../secret.txt", 403),
        (quote(str(tmp_path / "secret.txt")), 403),
        (".git/config", 403),
        ("sub", 403),
        ("nothere.md", 404),
        ("", 400),
    ] + ([("out.txt", 403)] if link else []):
        _, res = request(server, "GET", f"/api/file?client=a&path={path}")
        assert res.status == status, path
        assert b"secret" not in res.read()


def test_downloads_need_the_sign_in_and_a_core(server, tmp_path):
    (tmp_path / "a.txt").write_text("x")
    _, res = request(server, "GET", "/api/file?client=a&path=a.txt")
    assert res.status == 409  # no core for that page
    _started(server, tmp_path)
    _, res = request(server, "GET", "/api/file?client=a&path=a.txt", cookie=False)
    assert res.status == 401


def test_a_file_too_large_is_refused(server, tmp_path, monkeypatch):
    (tmp_path / "big.bin").write_bytes(b"x" * 20)
    monkeypatch.setattr(webui, "MAX_DOWNLOAD", 10)
    _started(server, tmp_path)
    _, res = request(server, "GET", "/api/file?client=a&path=big.bin")
    assert res.status == 413


def test_open_shows_safe_types_and_text_as_text(server, tmp_path):
    (tmp_path / "informe.pdf").write_bytes(b"%PDF-1.4 fake")
    (tmp_path / "foto.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (tmp_path / "notas.md").write_text("# hola ñ\n", encoding="utf-8")
    (tmp_path / "x.html").write_text("<script>alert(1)</script>")
    (tmp_path / "datos.bin").write_bytes(b"\x00\x01\x02binary")
    _started(server, tmp_path)
    expect = {
        "informe.pdf": "application/pdf",
        "foto.png": "image/png",
        "notas.md": "text/plain; charset=utf-8",
        "x.html": "text/plain; charset=utf-8",  # never as a page of the site
    }
    for name, kind in expect.items():
        _, res = request(server, "GET", f"/api/file?client=a&path={name}&open=1")
        assert res.status == 200, name
        assert res.getheader("Content-Type") == kind, name
        assert res.getheader("Content-Disposition").startswith("inline;"), name
        csp = res.getheader("Content-Security-Policy") or ""
        assert ("sandbox" in csp) == (kind != "application/pdf"), name
        res.read()
        _, res = request(server, "GET", f"/api/file?client=a&path={name}&check=1")
        assert json.loads(res.read())["opens"] is True
    _, res = request(server, "GET", "/api/file?client=a&path=datos.bin&open=1")
    assert res.status == 415
    _, res = request(server, "GET", "/api/file?client=a&path=datos.bin&check=1")
    assert json.loads(res.read())["opens"] is False
    # Open keeps the download's limits.
    _, res = request(server, "GET", "/api/file?client=a&path=../secret&open=1")
    assert res.status in (403, 404)
