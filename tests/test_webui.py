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

from quark import webui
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
    if cookie:
        hdrs["Cookie"] = f"{webui.COOKIE}=secret-token"
    hdrs.update(headers or {})
    conn.request(method, path, body=body, headers=hdrs)
    return conn, conn.getresponse()


def test_requests_need_the_token(server):
    _, res = request(server, "GET", "/", cookie=False)
    assert res.status == 401
    _, res = request(server, "POST", "/api/start?client=a", body="{}", cookie=False)
    assert res.status == 401
    _, res = request(server, "GET", "/?token=wrong", cookie=False)
    assert res.status == 403


def test_token_url_sets_a_strict_cookie_and_redirects(server):
    _, res = request(server, "GET", "/?token=secret-token&workspace=x", cookie=False)
    assert res.status == 303
    assert res.getheader("Location") == "/?workspace=x"
    cookie = res.getheader("Set-Cookie")
    assert "secret-token" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie


def test_index_carries_the_boot_data(server):
    _, res = request(server, "GET", "/")
    assert res.status == 200
    body = res.read().decode()
    assert "window.__QUARK_WEB__" in body
    assert json.dumps(server.workspace)[1:-1] in body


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
            headers={"Host": f"127.0.0.1:{port}", "Cookie": f"{webui.COOKIE}=stale"},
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
