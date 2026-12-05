"""OAuth for remote (HTTP) MCP servers, following the MCP authorization spec
(2026-07-28 revision): Protected Resource Metadata (RFC 9728) to find the
authorization server, RFC 8414 / OpenID Connect discovery, client registration
by pre-registered client, Client ID Metadata Document or Dynamic Client
Registration (in that order), authorization code + PKCE (S256) through the
browser and a loopback redirect, RFC 8707 `resource` on every request, RFC 9207
`iss` checks, and refresh tokens.

`quark mcp login <name>` runs the browser flow once; tokens are kept in
~/.quark/mcp-auth.json (mode 0600) and `_HttpTransport` adds them to every
request, refreshing them when they expire. Only httpx and the standard library
are used."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import httpx

from .config import CONFIG_DIR

AUTH_PATH = CONFIG_DIR / "mcp-auth.json"
# Quark's Client ID Metadata Document, served by the project's docs site
# (docs/oauth/client-metadata.json). Overridable per server with
# "oauth": {"client_metadata_url": "..."} ("" turns it off) or globally with
# QUARK_OAUTH_CLIENT_METADATA_URL.
CLIENT_METADATA_URL = "https://rmoya81.github.io/Quark/oauth/client-metadata.json"
DEFAULT_REDIRECT_PORT = 33418
REDIRECT_PATH = "/callback"
CLIENT_NAME = "Quark"
HTTP_TIMEOUT = 30.0
LOGIN_TIMEOUT = 300.0
EXPIRY_MARGIN = 60  # refresh this many seconds before the token says it expires
PROTOCOL_VERSION = "2025-06-18"


class OAuthError(Exception):
    pass


# --- helpers ----------------------------------------------------------------


def parse_www_authenticate(header: str | None) -> dict[str, str]:
    """Parameters of the Bearer challenge in a WWW-Authenticate header, e.g.
    {'resource_metadata': ..., 'scope': ..., 'error': ...}."""
    if not header:
        return {}
    index = header.lower().find("bearer")
    if index < 0:
        return {}
    text = header[index + len("bearer"):]
    params: dict[str, str] = {}
    position = 0
    while position < len(text):
        while position < len(text) and text[position] in " ,\t":
            position += 1
        equals = text.find("=", position)
        if equals < 0:
            break
        key = text[position:equals].strip().lower()
        if " " in key:  # start of another auth scheme
            break
        position = equals + 1
        if position < len(text) and text[position] == '"':
            position += 1
            value = []
            while position < len(text) and text[position] != '"':
                if text[position] == "\\" and position + 1 < len(text):
                    position += 1
                value.append(text[position])
                position += 1
            position += 1
            params[key] = "".join(value)
        else:
            end = text.find(",", position)
            end = len(text) if end < 0 else end
            params[key] = text[position:end].strip()
            position = end
    return params


def canonical_resource(url: str) -> str:
    """The server's canonical URI (RFC 8707): lowercase scheme and host, no
    fragment, no trailing slash."""
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), path, "", parsed.query, ""))


def _resource_covers(resource: str, server_url: str) -> bool:
    """Whether the resource named in Protected Resource Metadata may be used for
    this server: same origin, and its path is a prefix of the server's path."""
    resource_parsed, server_parsed = urlparse(canonical_resource(resource)), urlparse(canonical_resource(server_url))
    if (resource_parsed.scheme, resource_parsed.netloc) != (server_parsed.scheme, server_parsed.netloc):
        return False
    prefix = resource_parsed.path.rstrip("/")
    return server_parsed.path == prefix or server_parsed.path.startswith(prefix + "/") or not prefix


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def _get_json(http: httpx.Client, url: str) -> dict | None:
    try:
        response = http.get(url, headers={"Accept": "application/json", "MCP-Protocol-Version": PROTOCOL_VERSION})
    except httpx.HTTPError:
        return None
    if response.status_code != 200:
        return None
    try:
        data = response.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _scopes(text: str | None) -> list[str]:
    return [scope for scope in (text or "").split() if scope]


def _merge_scopes(*groups: list[str]) -> list[str]:
    merged: list[str] = []
    for group in groups:
        for scope in group:
            if scope not in merged:
                merged.append(scope)
    return merged


# --- discovery ----------------------------------------------------------------


def probe(http: httpx.Client, server_url: str) -> httpx.Response:
    """An unauthenticated `initialize`, to read the server's 401 challenge."""
    message = {
        "jsonrpc": "2.0",
        "id": 0,
        "method": "initialize",
        "params": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "quark", "version": "1"},
        },
    }
    return http.post(
        server_url,
        json=message,
        headers={"Accept": "application/json, text/event-stream", "Content-Type": "application/json"},
    )


def protected_resource_metadata_urls(server_url: str, challenge: dict[str, str]) -> list[str]:
    if challenge.get("resource_metadata"):
        return [challenge["resource_metadata"]]
    parsed = urlparse(server_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    urls = []
    path = parsed.path.rstrip("/")
    if path:
        urls.append(f"{origin}/.well-known/oauth-protected-resource{path}")
    urls.append(f"{origin}/.well-known/oauth-protected-resource")
    return urls


def discover_protected_resource(http: httpx.Client, server_url: str, challenge: dict[str, str]) -> dict:
    for url in protected_resource_metadata_urls(server_url, challenge):
        metadata = _get_json(http, url)
        if metadata and metadata.get("authorization_servers"):
            resource = metadata.get("resource")
            if resource and not _resource_covers(resource, server_url):
                raise OAuthError(f"protected resource metadata at {url} is for {resource}, not {server_url}")
            return metadata
    raise OAuthError(
        f"{server_url} gave no OAuth Protected Resource Metadata (RFC 9728), so its authorization server is unknown"
    )


def authorization_server_metadata_urls(issuer: str) -> list[str]:
    parsed = urlparse(issuer)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    path = parsed.path.rstrip("/")
    if path:
        return [
            f"{origin}/.well-known/oauth-authorization-server{path}",
            f"{origin}/.well-known/openid-configuration{path}",
            f"{origin}{path}/.well-known/openid-configuration",
        ]
    return [f"{origin}/.well-known/oauth-authorization-server", f"{origin}/.well-known/openid-configuration"]


def discover_authorization_server(http: httpx.Client, issuer: str) -> dict:
    for url in authorization_server_metadata_urls(issuer):
        metadata = _get_json(http, url)
        if metadata is None:
            continue
        # RFC 8414 §3.3: the document must name exactly the issuer we asked about.
        if metadata.get("issuer") != issuer:
            raise OAuthError(f"authorization server metadata at {url} names issuer {metadata.get('issuer')!r}, not {issuer!r}")
        for key in ("authorization_endpoint", "token_endpoint"):
            if not metadata.get(key):
                raise OAuthError(f"authorization server {issuer} has no {key}")
        if "S256" not in (metadata.get("code_challenge_methods_supported") or []):
            raise OAuthError(f"authorization server {issuer} doesn't advertise PKCE S256, which MCP requires")
        return metadata
    raise OAuthError(
        f"no authorization server metadata found for {issuer}. If this server accepts a token "
        'instead (e.g. a personal access token), put it in the entry\'s "headers": '
        '{"Authorization": "Bearer <token>"} in ~/.quark/mcp.json'
    )


# --- token store ------------------------------------------------------------------


class TokenStore:
    """~/.quark/mcp-auth.json: per-server tokens ("servers", keyed by the name in
    mcp.json) and dynamically registered clients ("clients", keyed by issuer, as
    the spec requires credentials to stay bound to the server that issued them)."""

    def __init__(self, path: Path | None = None):
        self.path = path or AUTH_PATH
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data.setdefault("servers", {})
        data.setdefault("clients", {})
        return data

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temp = tempfile.mkstemp(dir=self.path.parent, prefix=".mcp-auth.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2)
            os.chmod(temp, 0o600)
            os.replace(temp, self.path)
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise

    def server(self, name: str, server_url: str | None = None) -> dict | None:
        with self._lock:
            entry = self._load()["servers"].get(name)
        if entry and server_url and entry.get("server_url") != canonical_resource(server_url):
            return None  # the config now points somewhere else: don't send this token there
        return entry

    def set_server(self, name: str, entry: dict) -> None:
        with self._lock:
            data = self._load()
            data["servers"][name] = entry
            self._save(data)

    def update_server(self, name: str, **changes: Any) -> None:
        with self._lock:
            data = self._load()
            if name in data["servers"]:
                data["servers"][name].update(changes)
                self._save(data)

    def remove_server(self, name: str) -> bool:
        with self._lock:
            data = self._load()
            removed = data["servers"].pop(name, None) is not None
            if removed:
                self._save(data)
            return removed

    def client(self, issuer: str) -> dict | None:
        with self._lock:
            return self._load()["clients"].get(issuer)

    def set_client(self, issuer: str, client: dict) -> None:
        with self._lock:
            data = self._load()
            data["clients"][issuer] = client
            self._save(data)

    def names(self) -> list[str]:
        with self._lock:
            return sorted(self._load()["servers"])


# --- client registration ----------------------------------------------------------


def _client_metadata_url(oauth_settings: dict) -> str:
    if "client_metadata_url" in oauth_settings:
        return oauth_settings["client_metadata_url"] or ""
    return os.environ.get("QUARK_OAUTH_CLIENT_METADATA_URL", CLIENT_METADATA_URL)


def register_client(
    http: httpx.Client,
    as_metadata: dict,
    oauth_settings: dict,
    redirect_uri: str,
    scope: list[str],
    store: TokenStore,
) -> dict:
    """Picks a client, in the spec's order: pre-registered (from mcp.json), Client
    ID Metadata Document, Dynamic Client Registration (cached per issuer)."""
    issuer = as_metadata["issuer"]
    if oauth_settings.get("client_id"):
        return {
            "client_id": oauth_settings["client_id"],
            "client_secret": oauth_settings.get("client_secret"),
            "token_endpoint_auth_method": "client_secret_post" if oauth_settings.get("client_secret") else "none",
            "kind": "pre-registered",
        }
    metadata_url = _client_metadata_url(oauth_settings)
    if metadata_url and as_metadata.get("client_id_metadata_document_supported"):
        # Only if the document is really there and lists this redirect: otherwise the
        # authorization server would reject the login, and registration may still work.
        document = _get_json(http, metadata_url)
        if document and document.get("client_id") == metadata_url and redirect_uri in document.get("redirect_uris", []):
            return {"client_id": metadata_url, "token_endpoint_auth_method": "none", "kind": "metadata-document"}
    endpoint = as_metadata.get("registration_endpoint")
    if not endpoint:
        raise OAuthError(
            f"authorization server {issuer} supports neither Client ID Metadata Documents nor dynamic "
            'registration; register an OAuth client there yourself and add "oauth": {"client_id": "..."} '
            "to this server in ~/.quark/mcp.json"
        )
    cached = store.client(issuer)
    if cached and redirect_uri in cached.get("redirect_uris", []):
        expires = cached.get("client_secret_expires_at") or 0
        if not expires or expires > time.time() + EXPIRY_MARGIN:
            return cached
    request = {
        "client_name": CLIENT_NAME,
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "application_type": "native",
    }
    if scope:
        request["scope"] = " ".join(scope)
    response = http.post(endpoint, json=request, headers={"Accept": "application/json"})
    if response.status_code not in (200, 201):
        raise OAuthError(f"dynamic client registration at {endpoint} failed: {response.status_code} {response.text[:300]}")
    registered = response.json()
    if not registered.get("client_id"):
        raise OAuthError(f"dynamic client registration at {endpoint} returned no client_id")
    client = {
        "client_id": registered["client_id"],
        "client_secret": registered.get("client_secret"),
        "client_secret_expires_at": registered.get("client_secret_expires_at"),
        "token_endpoint_auth_method": registered.get(
            "token_endpoint_auth_method", "client_secret_basic" if registered.get("client_secret") else "none"
        ),
        "redirect_uris": registered.get("redirect_uris") or [redirect_uri],
        "kind": "dynamic",
    }
    store.set_client(issuer, client)
    return client


# --- token requests ----------------------------------------------------------------


def _token_request(http: httpx.Client, entry: dict, form: dict) -> dict:
    form = {**form, "resource": entry["resource"]}
    auth = None
    method = entry.get("token_endpoint_auth_method", "none")
    if entry.get("client_secret") and method == "client_secret_basic":
        auth = (entry["client_id"], entry["client_secret"])
    else:
        form["client_id"] = entry["client_id"]
        if entry.get("client_secret") and method == "client_secret_post":
            form["client_secret"] = entry["client_secret"]
    response = http.post(entry["token_endpoint"], data=form, auth=auth, headers={"Accept": "application/json"})
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code != 200 or "access_token" not in payload:
        detail = payload.get("error_description") or payload.get("error") or response.text[:300]
        raise OAuthError(f"token request failed ({response.status_code}): {detail}")
    if str(payload.get("token_type", "bearer")).lower() != "bearer":
        raise OAuthError(f"unsupported token type {payload.get('token_type')!r}")
    return payload


def _apply_tokens(entry: dict, payload: dict) -> dict:
    entry["access_token"] = payload["access_token"]
    if payload.get("refresh_token"):
        entry["refresh_token"] = payload["refresh_token"]
    expires_in = payload.get("expires_in")
    entry["expires_at"] = int(time.time() + float(expires_in)) if expires_in else None
    if payload.get("scope"):
        entry["granted_scope"] = payload["scope"]
    return entry


def refresh_tokens(http: httpx.Client, entry: dict) -> dict:
    if not entry.get("refresh_token"):
        raise OAuthError("no refresh token")
    payload = _token_request(http, entry, {"grant_type": "refresh_token", "refresh_token": entry["refresh_token"]})
    return _apply_tokens(entry, payload)


# --- browser login ---------------------------------------------------------------


class _CallbackServer:
    """One-shot loopback HTTP server that waits for the authorization redirect."""

    def __init__(self, port: int):
        self.params: dict[str, str] | None = None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib name
                parsed = urlparse(self.path)
                if parsed.path != REDIRECT_PATH:
                    self.send_response(404)
                    self.end_headers()
                    return
                owner.params = {key: values[0] for key, values in parse_qs(parsed.query).items()}
                ok = "code" in owner.params
                body = (
                    "<html><body style='font-family:sans-serif'><h2>Quark</h2><p>"
                    + ("Authorized. You can close this tab and go back to the terminal." if ok
                       else "Authorization did not complete. Check the terminal.")
                    + "</p></body></html>"
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):  # silence the default stderr logging
                pass

        try:
            self.server = HTTPServer(("127.0.0.1", port), Handler)
        except OSError as exc:
            raise OAuthError(f"can't listen on 127.0.0.1:{port} for the login redirect ({exc}); pass --port") from None
        self.server.timeout = 0.5
        self.port = self.server.server_port

    def wait(self, timeout: float) -> dict[str, str]:
        deadline = time.monotonic() + timeout
        while self.params is None and time.monotonic() < deadline:
            self.server.handle_request()
        self.server.server_close()
        if self.params is None:
            raise OAuthError(f"no authorization came back within {timeout:.0f}s")
        return self.params


def _check_issuer(params: dict[str, str], as_metadata: dict, issuer: str) -> None:
    """RFC 9207 §2.4 as the MCP spec tabulates it."""
    returned = params.get("iss")
    if returned is not None:
        if returned != issuer:
            raise OAuthError("the authorization response came from a different issuer; ignoring it")
    elif as_metadata.get("authorization_response_iss_parameter_supported"):
        raise OAuthError("the authorization response is missing the 'iss' parameter its server promises")


def login(
    name: str,
    settings: dict,
    *,
    store: TokenStore | None = None,
    port: int | None = None,
    open_browser: Callable[[str], Any] | None = webbrowser.open,
    paste: Callable[[], str] | None = None,
    say: Callable[[str], None] = print,
    http: httpx.Client | None = None,
    timeout: float = LOGIN_TIMEOUT,
) -> dict:
    """Runs the whole authorization flow for one remote MCP server and stores the
    tokens. `paste`, if given, reads the redirect URL from the user instead of
    listening for it (for a browser on another machine)."""
    server_url = settings.get("url")
    if not server_url:
        raise OAuthError(f"MCP server {name} has no 'url': OAuth is only for remote (HTTP) servers")
    store = store or TokenStore()
    oauth_settings = settings.get("oauth") or {}
    own_http = http is None
    http = http or httpx.Client(timeout=HTTP_TIMEOUT, follow_redirects=False)
    try:
        response = probe(http, server_url)
        challenge = parse_www_authenticate(response.headers.get("www-authenticate"))
        if response.status_code not in (401, 403) and not challenge:
            say(f"Note: {name} answered without asking for authorization (HTTP {response.status_code}); logging in anyway.")
        prm = discover_protected_resource(http, server_url, challenge)
        resource = canonical_resource(prm.get("resource") or server_url)
        issuer = oauth_settings.get("issuer") or prm["authorization_servers"][0]
        if issuer not in prm["authorization_servers"]:
            raise OAuthError(f"issuer {issuer} isn't one of the server's authorization servers")
        as_metadata = discover_authorization_server(http, issuer)

        previous = store.server(name, server_url) or {}
        if oauth_settings.get("scope"):
            scope = _scopes(oauth_settings["scope"])
        else:
            scope = _scopes(challenge.get("scope")) or list(prm.get("scopes_supported") or [])
        # Step-up: keep what was asked for before, plus what a 403 said was missing.
        scope = _merge_scopes(_scopes(previous.get("scope")), scope, _scopes(previous.get("needed_scope")))
        if "offline_access" in (as_metadata.get("scopes_supported") or []) and "offline_access" not in scope:
            scope.append("offline_access")

        callback = None if paste else _CallbackServer(DEFAULT_REDIRECT_PORT if port is None else port)
        redirect_port = callback.port if callback else (DEFAULT_REDIRECT_PORT if port is None else port)
        redirect_uri = f"http://127.0.0.1:{redirect_port}{REDIRECT_PATH}"
        try:
            client = register_client(http, as_metadata, oauth_settings, redirect_uri, scope, store)
            verifier, challenge_code = _pkce_pair()
            state = secrets.token_urlsafe(24)
            query = {
                "response_type": "code",
                "client_id": client["client_id"],
                "redirect_uri": redirect_uri,
                "code_challenge": challenge_code,
                "code_challenge_method": "S256",
                "state": state,
                "resource": resource,
            }
            if scope:
                query["scope"] = " ".join(scope)
            endpoint = as_metadata["authorization_endpoint"]
            authorize_url = endpoint + ("&" if "?" in endpoint else "?") + urlencode(query)
            say(f"Open this URL to authorize Quark with {name}:\n\n  {authorize_url}\n")
            if open_browser is not None:
                try:
                    open_browser(authorize_url)
                except Exception:  # noqa: BLE001 - the URL is printed anyway
                    pass
            if callback:
                say(f"Waiting for the browser to come back to {redirect_uri} ...")
                params = callback.wait(timeout)
            else:
                pasted = paste().strip()
                params = {key: values[0] for key, values in parse_qs(urlparse(pasted).query).items()}
        finally:
            if callback and callback.params is None:
                callback.server.server_close()

        _check_issuer(params, as_metadata, issuer)
        if params.get("state") != state:
            raise OAuthError("the authorization response's state doesn't match; ignoring it")
        if "error" in params:
            raise OAuthError(f"authorization refused: {params.get('error_description') or params['error']}")
        if not params.get("code"):
            raise OAuthError("the authorization response has no code")

        entry = {
            "server_url": canonical_resource(server_url),
            "resource": resource,
            "issuer": issuer,
            "token_endpoint": as_metadata["token_endpoint"],
            "client_id": client["client_id"],
            "client_secret": client.get("client_secret"),
            "token_endpoint_auth_method": client.get("token_endpoint_auth_method", "none"),
            "scope": " ".join(scope),
        }
        payload = _token_request(
            http,
            entry,
            {
                "grant_type": "authorization_code",
                "code": params["code"],
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            },
        )
        entry = _apply_tokens(entry, payload)
        store.set_server(name, entry)
        return entry
    finally:
        if own_http:
            http.close()


# --- runtime --------------------------------------------------------------------


class McpOAuth:
    """Supplies the bearer token for one server's requests, refreshing it when
    it's about to expire or the server answers 401."""

    def __init__(self, name: str, server_url: str, store: TokenStore | None = None):
        self.name = name
        self.server_url = server_url
        self.store = store or TokenStore()
        self._lock = threading.Lock()

    def access_token(self) -> str | None:
        with self._lock:
            entry = self.store.server(self.name, self.server_url)
            if not entry or not entry.get("access_token"):
                return None
            expires_at = entry.get("expires_at")
            if expires_at and expires_at - EXPIRY_MARGIN < time.time() and entry.get("refresh_token"):
                entry = self._refresh(entry) or entry
            return entry.get("access_token")

    def refresh(self) -> bool:
        """After a 401: try the refresh token once. True if there's a new token."""
        with self._lock:
            entry = self.store.server(self.name, self.server_url)
            return bool(entry and entry.get("refresh_token") and self._refresh(entry))

    def _refresh(self, entry: dict) -> dict | None:
        try:
            with httpx.Client(timeout=HTTP_TIMEOUT) as http:
                entry = refresh_tokens(http, entry)
        except (OAuthError, httpx.HTTPError):
            return None
        self.store.set_server(self.name, entry)
        return entry

    def note_needed_scope(self, scope: str) -> None:
        """A 403 insufficient_scope: remember the scopes so the next login asks for them."""
        if scope:
            self.store.update_server(self.name, needed_scope=scope)

    def login_hint(self) -> str:
        return f"run `quark mcp login {self.name}`"
