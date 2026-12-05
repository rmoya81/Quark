from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import pytest

from quark import mcp_oauth
from quark.mcp_oauth import (
    OAuthError,
    TokenStore,
    authorization_server_metadata_urls,
    canonical_resource,
    login,
    parse_www_authenticate,
    protected_resource_metadata_urls,
)
from quark.tools.evidence import FileEvidence
from quark.tools.mcp import McpError, McpServer, load_mcp


class FakeOAuthWorld:
    """One local HTTP server playing both the MCP server (/mcp, protected) and
    its authorization server (/as), configurable per test."""

    def __init__(self, cimd=False, iss_mode="correct", wrong_issuer=False, challenge_scope="tools:read",
                 expires_in=3600, use_header_metadata=True, as_path="/as"):
        self.cimd = cimd
        self.iss_mode = iss_mode
        self.wrong_issuer = wrong_issuer
        self.challenge_scope = challenge_scope
        self.expires_in = expires_in
        self.use_header_metadata = use_header_metadata
        self.as_path = as_path
        self.registrations: list[dict] = []
        self.token_requests: list[dict] = []
        self.authorize_requests: list[dict] = []
        self.codes: dict[str, dict] = {}
        self.valid_tokens: set[str] = set()
        self.refresh_tokens: set[str] = set()
        self.require_scope: str | None = None
        self.cimd_redirect: str | None = None
        self.counter = 0
        world = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, status, payload, headers=None):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                parsed = urlparse(self.path)
                base = world.base
                if parsed.path == "/client.json":
                    return self._json(200, {
                        "client_id": f"{base}/client.json",
                        "client_name": "Quark",
                        "redirect_uris": [world.cimd_redirect] if world.cimd_redirect else [],
                    })
                if parsed.path in ("/.well-known/oauth-protected-resource/mcp", "/prm"):
                    if parsed.path == "/prm" or not world.use_header_metadata:
                        return self._json(200, {
                            "resource": f"{base}/mcp",
                            "authorization_servers": [world.issuer],
                            "scopes_supported": ["tools:read"],
                        })
                if parsed.path == f"/.well-known/oauth-authorization-server{world.as_path}":
                    metadata = {
                        "issuer": "https://evil.example" if world.wrong_issuer else world.issuer,
                        "authorization_endpoint": f"{base}{world.as_path}/authorize",
                        "token_endpoint": f"{base}{world.as_path}/token",
                        "registration_endpoint": f"{base}{world.as_path}/register",
                        "code_challenge_methods_supported": ["S256"],
                        "scopes_supported": ["tools:read", "tools:write", "offline_access"],
                        "authorization_response_iss_parameter_supported": world.iss_mode != "absent-ok",
                    }
                    if world.cimd:
                        metadata["client_id_metadata_document_supported"] = True
                    return self._json(200, metadata)
                if parsed.path == f"{world.as_path}/authorize":
                    query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                    world.authorize_requests.append(query)
                    code = f"code{len(world.codes)}"
                    world.codes[code] = query
                    back = {"code": code, "state": query["state"]}
                    if world.iss_mode == "correct":
                        back["iss"] = world.issuer
                    elif world.iss_mode == "wrong":
                        back["iss"] = "https://other.example"
                    self.send_response(302)
                    self.send_header("Location", query["redirect_uri"] + "?" + urlencode(back))
                    self.end_headers()
                    return
                self._json(404, {})

            def do_POST(self):  # noqa: N802
                parsed = urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode()
                if parsed.path == f"{world.as_path}/register":
                    request = json.loads(raw)
                    world.registrations.append(request)
                    return self._json(201, {"client_id": "dyn-client", **request})
                if parsed.path == f"{world.as_path}/token":
                    form = {k: v[0] for k, v in parse_qs(raw).items()}
                    world.token_requests.append(form)
                    if form["grant_type"] == "authorization_code":
                        original = world.codes.pop(form["code"], None)
                        expected = base64.urlsafe_b64encode(
                            hashlib.sha256(form["code_verifier"].encode()).digest()
                        ).decode().rstrip("=")
                        if not original or original["code_challenge"] != expected:
                            return self._json(400, {"error": "invalid_grant"})
                    elif form["grant_type"] == "refresh_token":
                        if form["refresh_token"] not in world.refresh_tokens:
                            return self._json(400, {"error": "invalid_grant"})
                    world.counter += 1
                    access, refresh = f"at{world.counter}", f"rt{world.counter}"
                    world.valid_tokens.add(access)
                    world.refresh_tokens.add(refresh)
                    return self._json(200, {
                        "access_token": access, "token_type": "Bearer",
                        "expires_in": world.expires_in, "refresh_token": refresh,
                    })
                if parsed.path == "/mcp":
                    auth = self.headers.get("Authorization", "")
                    token = auth.removeprefix("Bearer ")
                    if token not in world.valid_tokens:
                        challenge = f'Bearer scope="{world.challenge_scope}"'
                        if world.use_header_metadata:
                            challenge += f', resource_metadata="{world.base}/prm"'
                        return self._json(401, {}, {"WWW-Authenticate": challenge})
                    message = json.loads(raw)
                    if "id" not in message:
                        self.send_response(202)
                        self.end_headers()
                        return
                    if world.require_scope and message["method"] == "tools/call":
                        return self._json(403, {}, {
                            "WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{world.require_scope}"'
                        })
                    if message["method"] == "initialize":
                        result = {"protocolVersion": "2025-06-18", "capabilities": {}}
                    elif message["method"] == "tools/list":
                        result = {"tools": [{"name": "whoami", "inputSchema": {"type": "object", "properties": {}}}]}
                    else:
                        result = {"content": [{"type": "text", "text": f"token {token}"}]}
                    return self._json(200, {"jsonrpc": "2.0", "id": message["id"], "result": result})
                self._json(404, {})

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.issuer = f"{self.base}{self.as_path}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"{self.base}/mcp"

    def close(self):
        self.server.shutdown()


@pytest.fixture
def world_factory():
    worlds = []

    def make(**kwargs):
        world = FakeOAuthWorld(**kwargs)
        worlds.append(world)
        return world

    yield make
    for world in worlds:
        world.close()


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "mcp-auth.json"
    monkeypatch.setattr(mcp_oauth, "AUTH_PATH", path)
    return TokenStore(path)


def browser():
    """A fake browser: follows the authorization redirect back to Quark's loopback server."""
    def open_url(url):
        threading.Thread(target=lambda: httpx.get(url, follow_redirects=True, timeout=10), daemon=True).start()
    return open_url


def do_login(world, store, port=0, **kwargs):
    return login("remote", {"url": world.url, **kwargs.pop("settings", {})}, store=store, port=port,
                 open_browser=browser(), say=lambda _: None, timeout=10, **kwargs)


def test_parse_www_authenticate():
    params = parse_www_authenticate(
        'Bearer resource_metadata="https://x/.well-known/oauth-protected-resource", scope="a b", error=invalid_token'
    )
    assert params == {
        "resource_metadata": "https://x/.well-known/oauth-protected-resource",
        "scope": "a b",
        "error": "invalid_token",
    }
    assert parse_www_authenticate(None) == {}
    assert parse_www_authenticate("Basic realm=x") == {}


def test_discovery_url_orders():
    assert protected_resource_metadata_urls("https://ex.com/public/mcp", {}) == [
        "https://ex.com/.well-known/oauth-protected-resource/public/mcp",
        "https://ex.com/.well-known/oauth-protected-resource",
    ]
    assert protected_resource_metadata_urls("https://ex.com/mcp", {"resource_metadata": "https://m"}) == ["https://m"]
    assert authorization_server_metadata_urls("https://auth.ex.com/tenant1") == [
        "https://auth.ex.com/.well-known/oauth-authorization-server/tenant1",
        "https://auth.ex.com/.well-known/openid-configuration/tenant1",
        "https://auth.ex.com/tenant1/.well-known/openid-configuration",
    ]
    assert authorization_server_metadata_urls("https://auth.ex.com") == [
        "https://auth.ex.com/.well-known/oauth-authorization-server",
        "https://auth.ex.com/.well-known/openid-configuration",
    ]
    assert canonical_resource("HTTPS://MCP.Example.com/mcp/#frag") == "https://mcp.example.com/mcp"


def test_login_with_dynamic_registration_then_tools_use_the_token(world_factory, store, tmp_path):
    import socket

    world = world_factory()
    with socket.socket() as probe_socket:
        probe_socket.bind(("127.0.0.1", 0))
        port = probe_socket.getsockname()[1]
    entry = do_login(world, store, port=port)

    assert entry["access_token"] == "at1" and entry["refresh_token"] == "rt1"
    assert world.registrations[0]["application_type"] == "native"
    assert world.registrations[0]["redirect_uris"][0].startswith("http://127.0.0.1:")
    authorize = world.authorize_requests[0]
    assert authorize["code_challenge_method"] == "S256"
    assert authorize["resource"] == world.url
    assert authorize["scope"] == "tools:read offline_access"  # challenge scope + refresh tokens
    assert world.token_requests[0]["resource"] == world.url
    assert (store.path.stat().st_mode & 0o777) == 0o600 or __import__("os").name == "nt"

    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"remote": {"url": world.url}}}))
    manager = load_mcp(config, "auto", FileEvidence())
    try:
        assert manager.warnings == []
        assert manager.tools[0].run() == "token at1"
    finally:
        manager.close()

    # A second login on the same redirect port reuses the client registered for this issuer.
    do_login(world, store, port=port)
    assert len(world.registrations) == 1


def test_login_falls_back_to_well_known_metadata(world_factory, store):
    world = world_factory(use_header_metadata=False)
    assert do_login(world, store)["access_token"] == "at1"


def test_login_uses_client_id_metadata_document_when_supported(world_factory, store):
    import socket

    world = world_factory(cimd=True)
    with socket.socket() as probe_socket:
        probe_socket.bind(("127.0.0.1", 0))
        port = probe_socket.getsockname()[1]
    world.cimd_redirect = f"http://127.0.0.1:{port}/callback"
    metadata_url = f"{world.base}/client.json"
    do_login(world, store, port=port, settings={"oauth": {"client_metadata_url": metadata_url}})
    assert world.registrations == []
    assert world.authorize_requests[0]["client_id"] == metadata_url
    assert world.token_requests[0]["client_id"] == metadata_url


def test_unreachable_or_mismatched_metadata_document_falls_back_to_registration(world_factory, store):
    world = world_factory(cimd=True)
    do_login(world, store, settings={"oauth": {"client_metadata_url": "http://127.0.0.1:9/client.json"}})
    assert len(world.registrations) == 1
    # Reachable, but it doesn't list this redirect URI (another port): registration again.
    world.cimd_redirect = "http://127.0.0.1:1/callback"
    do_login(world, store, settings={"oauth": {"client_metadata_url": f"{world.base}/client.json"}})
    assert world.authorize_requests[-1]["client_id"] == "dyn-client"


def test_pre_registered_client_wins(world_factory, store):
    world = world_factory(cimd=True)
    do_login(world, store, settings={"oauth": {"client_id": "mine", "scope": "tools:write"}})
    assert world.registrations == []
    assert world.authorize_requests[0]["client_id"] == "mine"
    assert world.authorize_requests[0]["scope"] == "tools:write offline_access"


def test_wrong_iss_in_response_is_rejected(world_factory, store):
    world = world_factory(iss_mode="wrong")
    with pytest.raises(OAuthError, match="different issuer"):
        do_login(world, store)
    assert world.token_requests == []  # the code never reached the token endpoint


def test_missing_iss_rejected_when_server_promises_it(world_factory, store):
    world = world_factory(iss_mode="absent")
    with pytest.raises(OAuthError, match="missing the 'iss'"):
        do_login(world, store)


def test_metadata_with_other_issuer_is_rejected(world_factory, store):
    world = world_factory(wrong_issuer=True)
    with pytest.raises(OAuthError, match="names issuer"):
        do_login(world, store)


def test_paste_mode_reads_the_redirect_url(world_factory, store):
    world = world_factory()
    captured = {}

    def remember(url):
        captured["url"] = url

    def paste():
        response = httpx.get(captured["url"], follow_redirects=False)
        return response.headers["location"]

    entry = login("remote", {"url": world.url}, store=store, port=0, open_browser=remember,
                  paste=paste, say=lambda _: None)
    assert entry["access_token"] == "at1"


def test_expired_token_is_refreshed_before_use(world_factory, store, tmp_path):
    world = world_factory()
    do_login(world, store)
    store.update_server("remote", expires_at=int(time.time()) - 10)

    server = McpServer("remote", {"url": world.url})
    try:
        server.start()
        assert world.token_requests[-1]["grant_type"] == "refresh_token"
        assert store.server("remote")["access_token"] == "at2"
    finally:
        server.close()


def test_401_triggers_one_refresh_and_retry(world_factory, store):
    world = world_factory()
    do_login(world, store)
    world.valid_tokens.clear()  # server revoked the access token; refresh token still good

    server = McpServer("remote", {"url": world.url})
    try:
        server.start()
        assert store.server("remote")["access_token"] == "at2"
    finally:
        server.close()


def test_without_login_the_error_says_how_to_log_in(world_factory, store):
    world = world_factory()
    server = McpServer("remote", {"url": world.url})
    with pytest.raises(McpError, match="quark mcp login remote"):
        server.start()


def test_insufficient_scope_is_remembered_for_next_login(world_factory, store):
    world = world_factory()
    do_login(world, store)
    world.require_scope = "tools:write"
    server = McpServer("remote", {"url": world.url})
    try:
        server.start()
        with pytest.raises(McpError, match="more permissions"):
            server.call("tools/call", {"name": "whoami", "arguments": {}})
    finally:
        server.close()
    assert store.server("remote")["needed_scope"] == "tools:write"

    do_login(world, store)
    assert world.authorize_requests[-1]["scope"] == "tools:read offline_access tools:write"


def test_token_is_not_sent_if_the_server_url_changed(world_factory, store):
    world = world_factory()
    do_login(world, store)
    assert store.server("remote", world.url) is not None
    assert store.server("remote", "https://elsewhere.example/mcp") is None


def test_hand_written_authorization_header_wins(world_factory, store):
    world = world_factory()
    do_login(world, store)
    server = McpServer("remote", {"url": world.url, "headers": {"Authorization": "Bearer manual"}})
    with pytest.raises(McpError, match="needs authorization"):
        server.start()


def test_cli_login_and_logout(world_factory, store, tmp_path, monkeypatch, capsys):
    from quark import cli, mcp_catalog

    world = world_factory()
    config = tmp_path / "mcp.json"
    monkeypatch.setattr(mcp_catalog, "MCP_CONFIG_PATH", config)
    assert cli.main(["mcp", "add", "remote", "--url", world.url]) == 0
    assert json.loads(config.read_text())["mcpServers"]["remote"] == {"url": world.url}

    real_login = mcp_oauth.login
    monkeypatch.setattr(
        mcp_oauth, "login",
        lambda name, settings, **kw: real_login(name, settings, **{**kw, "port": 0, "open_browser": browser(), "timeout": 10}),
    )
    assert cli.main(["mcp", "login", "remote"]) == 0
    assert "Logged in to 'remote'" in capsys.readouterr().out
    assert cli.main(["mcp", "logout", "remote"]) == 0
    assert store.server("remote") is None
    assert cli.main(["mcp", "login", "missing"]) == 1
