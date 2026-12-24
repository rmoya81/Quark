"""Sign in with ChatGPT: use the ChatGPT plan someone already pays for instead of an API key.

OpenAI documents this for open-source apps that run on the user's own computer or server
(https://developers.openai.com/siwc/token-sharing-open-source): the app registers itself
during sign-in ("dynamic agent client"), the user approves it in the browser, and the app
gets an OAuth token that the public Responses API accepts with usage counted against the
user's ChatGPT plan. No client secret, no partner key.

What this module does, following those docs step by step:

* one stable, opaque host id per installation (``urn:uuid:...``), made before the first
  sign-in and never derived from the user;
* authorization code + PKCE (S256) + state + OIDC nonce through the system browser and a
  loopback redirect on ``127.0.0.1`` (``/auth/callback``; port 1455 for the first
  registration, any free port later);
* the issued ``client_id`` saved per account and reused for later sign-ins (with
  ``id_token_hint``), never ``dynamic_agent_client``;
* the ID token checked (RS256 signature against OpenAI's JWKS, issuer, audience, expiry,
  nonce) and the ``chatgpt.tokens.use.direct`` scope required before any request;
* credentials in ``~/.quark/chatgpt-auth.json`` (mode 0600, written atomically), refreshed
  shortly before they expire under a file lock so two Quark processes never race the
  rotating refresh token;
* sign-out revokes the refresh token at the revocation endpoint before clearing it.

Only httpx and the standard library are used (the RSA check is a few lines of PKCS#1 v1.5).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, urlencode, urlparse

from .config import CONFIG_DIR
from .lazy import lazy_import

httpx = lazy_import("httpx")  # imported on first use, not at start: see quark/lazy.py

AUTH_PATH = CONFIG_DIR / "chatgpt-auth.json"
LOCK_PATH = CONFIG_DIR / "chatgpt-auth.lock"

ISSUER = "https://auth.openai.com"
API_BASE = "https://api.openai.com/v1"
AGENT_NAME = "Quark"
DYNAMIC_CLIENT = "dynamic_agent_client"
IDENTITY_SCOPES = ("openid", "profile", "email")
PLAN_SCOPES = ("offline_access", "resource.invoke", "chatgpt.tokens.use.direct")
PLAN_SCOPE = "chatgpt.tokens.use.direct"
FIRST_PORT = 1455  # the docs' example port for the first registration
CALLBACK_PATH = "/auth/callback"
USAGE_URL = "https://chatgpt.com/settings/usage"
HTTP_TIMEOUT = 30.0
LOGIN_TIMEOUT = 300.0
REFRESH_MARGIN = 300  # refresh this many seconds before the access token expires
CLOCK_SKEW = 120

# Refresh errors after which the refresh token is useless and the user must sign in again.
DEAD_REFRESH_CODES = {
    "invalid_grant",
    "invalid_refresh_token",
    "token_expired",
    "refresh_token_expired",
    "refresh_token_invalidated",
    "refresh_token_reused",
}

# SHA-256 DigestInfo prefix (RFC 8017 §9.2, note 1), for checking RS256 signatures.
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


class ChatGPTAuthError(Exception):
    """Something the user has to act on: sign in again, approve plan use, a refused grant."""


def issuer() -> str:
    # Only for tests against a local fake server; nobody needs to change it.
    return os.environ.get("QUARK_CHATGPT_ISSUER", ISSUER).rstrip("/")


def api_base() -> str:
    return os.environ.get("QUARK_CHATGPT_API_BASE", API_BASE).rstrip("/")


# --- small helpers --------------------------------------------------------------


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def rs256_verify(jwk: dict, message: bytes, signature: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 with SHA-256, the only algorithm OpenAI's discovery document lists."""
    try:
        n = int.from_bytes(_b64url_decode(jwk["n"]), "big")
        e = int.from_bytes(_b64url_decode(jwk["e"]), "big")
    except (KeyError, ValueError):
        return False
    size = (n.bit_length() + 7) // 8
    if size < 256 or len(signature) != size:  # under 2048 bits isn't acceptable
        return False
    recovered = pow(int.from_bytes(signature, "big"), e, n).to_bytes(size, "big")
    digest = _SHA256_DIGEST_INFO + hashlib.sha256(message).digest()
    expected = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    return hmac.compare_digest(recovered, expected)


def _jwt_parts(token: str) -> tuple[dict, dict, bytes, bytes]:
    try:
        head, body, sig = token.split(".")
        header = json.loads(_b64url_decode(head))
        claims = json.loads(_b64url_decode(body))
        return header, claims, f"{head}.{body}".encode(), _b64url_decode(sig)
    except (ValueError, TypeError) as exc:
        raise ChatGPTAuthError("OpenAI sent an ID token Quark can't read") from exc


def _discovery(http: httpx.Client) -> dict:
    response = http.get(f"{issuer()}/.well-known/openid-configuration")
    response.raise_for_status()
    data = response.json()
    if data.get("issuer", "").rstrip("/") != issuer():
        raise ChatGPTAuthError("OpenAI's sign-in discovery document names a different issuer")
    return data


def validate_id_token(http: httpx.Client, id_token: str, client_id: str, nonce: str | None, metadata: dict) -> dict:
    """The checks the docs ask for: signature against the published JWKS, issuer, audience
    (the issued client id), expiry and the nonce of this attempt. Returns the claims."""
    header, claims, signed, signature = _jwt_parts(id_token)
    if header.get("alg") != "RS256":
        raise ChatGPTAuthError(f"unexpected ID token algorithm {header.get('alg')!r}")
    response = http.get(metadata["jwks_uri"])
    response.raise_for_status()
    keys = [k for k in response.json().get("keys", []) if k.get("kty") == "RSA"]
    if header.get("kid"):
        keys = [k for k in keys if k.get("kid") == header["kid"]]
    if not any(rs256_verify(k, signed, signature) for k in keys):
        raise ChatGPTAuthError("the ID token's signature doesn't check out; not signing in")
    if str(claims.get("iss", "")).rstrip("/") != issuer():
        raise ChatGPTAuthError("the ID token comes from a different issuer")
    audience = claims.get("aud")
    if client_id not in (audience if isinstance(audience, list) else [audience]):
        raise ChatGPTAuthError("the ID token was issued to a different app")
    now = time.time()
    if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < now - CLOCK_SKEW:
        raise ChatGPTAuthError("the ID token has expired")
    if nonce is not None and claims.get("nonce") != nonce:
        raise ChatGPTAuthError("the ID token's nonce doesn't match this sign-in")
    if not claims.get("sub"):
        raise ChatGPTAuthError("the ID token has no subject")
    return claims


# --- the credential file ----------------------------------------------------------


@contextlib.contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    """An exclusive lock across processes (refresh tokens rotate: two refreshing at once
    would make one of them use a token the other already spent)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(path, "a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class CredentialStore:
    """~/.quark/chatgpt-auth.json: this host's id, one record per signed-in account (keyed by
    the issued client id, as the docs ask), which one is active, and which ones have already
    seen the "You're using your ChatGPT plan" notice."""

    def __init__(self, path: Path | None = None, lock_path: Path | None = None):
        self.path = path or AUTH_PATH
        self.lock_path = lock_path or (self.path.parent / (self.path.stem + ".lock"))
        self._thread_lock = threading.RLock()

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        with self._thread_lock, _file_lock(self.lock_path):
            yield

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        data.setdefault("accounts", {})
        return data

    def save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temp = tempfile.mkstemp(dir=self.path.parent, prefix=".chatgpt-auth.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2)
            os.chmod(temp, 0o600)
            os.replace(temp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temp)
            raise

    def host_id(self) -> str:
        """Made once, before the first sign-in, and kept for as long as this installation is."""
        with self.locked():
            data = self.load()
            if not data.get("host_id"):
                data["host_id"] = f"urn:uuid:{uuid.uuid4()}"
                self.save(data)
            return data["host_id"]

    def active(self) -> dict | None:
        data = self.load()
        account = data["accounts"].get(data.get("active") or "")
        return account if account and account.get("access_token") else None

    def account(self, client_id: str) -> dict | None:
        return self.load()["accounts"].get(client_id)

    def accounts(self) -> list[dict]:
        return list(self.load()["accounts"].values())


# --- sign-in --------------------------------------------------------------------


class _CallbackServer:
    """Loopback listener for the redirect, started before the browser opens."""

    def __init__(self, port: int):
        self.params: dict[str, str] | None = None
        owner = self
        from http.server import BaseHTTPRequestHandler, HTTPServer  # only signing in needs it

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib name
                parsed = urlparse(self.path)
                if parsed.path != CALLBACK_PATH:
                    self.send_response(404)
                    self.end_headers()
                    return
                owner.params = {key: values[0] for key, values in parse_qs(parsed.query).items()}
                ok = "code" in owner.params
                body = (
                    "<!doctype html><meta charset=utf-8><title>Quark</title>"
                    "<body style='font-family:system-ui,sans-serif;max-width:32em;margin:4em auto'>"
                    "<h2>Quark</h2><p>"
                    + ("Signed in with ChatGPT. You can close this tab and go back to Quark." if ok
                       else "Sign-in didn't complete. Look at Quark for what happened.")
                    + "</p></body>"
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", port), Handler)
        self.server.timeout = 0.5
        self.port = self.server.server_port

    def wait(self, timeout: float) -> dict[str, str]:
        deadline = time.monotonic() + timeout
        try:
            while self.params is None and time.monotonic() < deadline:
                self.server.handle_request()
        finally:
            self.server.server_close()
        if self.params is None:
            raise ChatGPTAuthError(f"the browser didn't come back within {timeout:.0f}s")
        return self.params


def _open_listener(port: int | None) -> _CallbackServer:
    if port is not None:
        try:
            return _CallbackServer(port)
        except OSError as exc:
            raise ChatGPTAuthError(f"can't listen on 127.0.0.1:{port} for the sign-in ({exc})") from None
    try:
        return _CallbackServer(FIRST_PORT)
    except OSError:
        return _CallbackServer(0)  # only the port may differ from the registration's


def _scopes_of(payload: dict) -> list[str]:
    return sorted(set(str(payload.get("scope") or "").split()))


def _token_form(http: httpx.Client, metadata: dict, form: dict) -> dict:
    response = http.post(
        metadata["token_endpoint"], data=form, headers={"Accept": "application/json"}
    )
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.is_error or not isinstance(payload, dict) or "access_token" not in payload:
        error = payload.get("error") if isinstance(payload, dict) else None
        code = error.get("code") if isinstance(error, dict) else error
        detail = (payload.get("error_description") if isinstance(payload, dict) else None) or code or response.text[:200]
        exc = ChatGPTAuthError(f"OpenAI refused the token request (HTTP {response.status_code}): {detail}")
        exc.code = code  # type: ignore[attr-defined]
        raise exc
    return payload


def _record_from_tokens(payload: dict, claims: dict, client_id: str, host_id: str) -> dict:
    now = time.time()
    return {
        "email": claims.get("email"),
        "name": claims.get("name"),
        "issuer": issuer(),
        "subject": claims["sub"],
        "client_id": client_id,
        "ext_agent_host_id": host_id,
        "id_token": payload.get("id_token"),
        "access_token": payload["access_token"],
        "refresh_token": payload.get("refresh_token"),
        "token_type": payload.get("token_type", "Bearer"),
        "expires_in": int(payload.get("expires_in") or 3600),
        "expires_at": now + int(payload.get("expires_in") or 3600),
        "earliest_refresh_at": payload.get("earliest_refresh_at"),
        "scopes": _scopes_of(payload),
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
    }


def login(
    *,
    store: CredentialStore | None = None,
    new_account: bool = False,
    port: int | None = None,
    open_browser: Callable[[str], Any] | None | str = "default",
    paste: Callable[[], str] | None = None,
    say: Callable[[str], None] = print,
    http: httpx.Client | None = None,
    timeout: float = LOGIN_TIMEOUT,
) -> dict:
    """Signs in (first time: registers Quark as an agent of this ChatGPT account) and saves
    the credentials. With an account already saved, signs in to that one again unless
    `new_account`. `paste` reads the address the browser ended on instead of listening for
    it, for a browser on another machine. Returns the saved account record."""
    if open_browser == "default":
        import webbrowser  # here, not at start

        open_browser = webbrowser.open
    store = store or CredentialStore()
    own_http = http is None
    http = http or httpx.Client(timeout=HTTP_TIMEOUT, follow_redirects=False)
    try:
        metadata = _discovery(http)
        host_id = store.host_id()
        previous = None if new_account else store.active() or _last_account(store)
        client_id = previous["client_id"] if previous else DYNAMIC_CLIENT

        callback = None if paste else _open_listener(port)
        redirect_port = callback.port if callback else (port or FIRST_PORT)
        redirect_uri = f"http://127.0.0.1:{redirect_port}{CALLBACK_PATH}"
        verifier, challenge = _pkce_pair()
        state = secrets.token_urlsafe(24)
        nonce = secrets.token_urlsafe(24)
        query = {
            "client_id": client_id,
            "ext_agent_host_id": host_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": " ".join(IDENTITY_SCOPES + PLAN_SCOPES),
            "resource": API_BASE,
            "state": state,
            "nonce": nonce,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
        if client_id == DYNAMIC_CLIENT:
            query["agent_name_hint"] = AGENT_NAME
        else:
            if previous.get("id_token"):
                query["id_token_hint"] = previous["id_token"]
            if previous.get("email"):
                query["login_hint"] = previous["email"]
            if PLAN_SCOPE not in (previous.get("scopes") or []):
                query["prompt"] = "consent"  # asked again for plan use after a decline
        url = metadata["authorization_endpoint"] + "?" + urlencode(query)
        try:
            # The address can carry an id_token_hint: show it, but it is never logged anywhere.
            say("Opening your browser to sign in with ChatGPT. If it doesn't open, visit:\n\n  " + url + "\n")
            if open_browser is not None:
                with contextlib.suppress(Exception):
                    open_browser(url)
            if callback:
                say(f"Waiting for the browser to come back to {redirect_uri} ...")
                params = callback.wait(timeout)
            else:
                pasted = paste().strip()
                params = {key: values[0] for key, values in parse_qs(urlparse(pasted).query).items()}
        finally:
            if callback and callback.params is None:
                callback.server.server_close()

        if params.get("state") != state:
            raise ChatGPTAuthError("the sign-in response doesn't match this attempt (state); ignoring it")
        if params.get("iss") and params["iss"].rstrip("/") != issuer():
            raise ChatGPTAuthError("the sign-in response came from a different issuer; ignoring it")
        if metadata.get("authorization_response_iss_parameter_supported") and not params.get("iss"):
            raise ChatGPTAuthError("the sign-in response is missing the issuer it promises; ignoring it")
        if params.get("error") == "access_denied":
            raise ChatGPTAuthError("you declined the sign-in, so Quark can't use your ChatGPT plan")
        if params.get("error"):
            raise ChatGPTAuthError(f"sign-in refused: {params.get('error_description') or params['error']}")
        if not params.get("code"):
            raise ChatGPTAuthError("the sign-in response has no authorization code")
        if client_id == DYNAMIC_CLIENT:
            issued = params.get("client_id")
            if not issued or issued == DYNAMIC_CLIENT:
                raise ChatGPTAuthError("OpenAI didn't finish registering Quark (no client id came back)")
            client_id = issued
        elif params.get("client_id") and params["client_id"] != client_id:
            raise ChatGPTAuthError("the sign-in came back for a different registration; ignoring it")

        payload = _token_form(
            http,
            metadata,
            {
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": params["code"],
                "code_verifier": verifier,
                "redirect_uri": redirect_uri,
                "resource": API_BASE,
            },
        )
        if not payload.get("id_token"):
            raise ChatGPTAuthError("OpenAI sent no ID token")
        claims = validate_id_token(http, payload["id_token"], client_id, nonce, metadata)
        if previous and previous.get("client_id") == client_id and previous.get("subject") != claims["sub"]:
            raise ChatGPTAuthError(
                "you signed in with a different ChatGPT account than the saved one; "
                "use `quark login chatgpt --new-account` to add it"
            )
        record = _record_from_tokens(payload, claims, client_id, host_id)
        with store.locked():
            data = store.load()
            data["accounts"][client_id] = record
            data["active"] = client_id
            store.save(data)
        if PLAN_SCOPE not in record["scopes"]:
            raise ChatGPTAuthError(
                "you're signed in, but plan use wasn't allowed, so Quark can't send requests with it. "
                "Run `quark login chatgpt` again and allow it, or use an API key instead."
            )
        return record
    finally:
        if own_http:
            http.close()


def _last_account(store: CredentialStore) -> dict | None:
    """The account this host signed in to last, even if signed out since (its registration
    is kept so signing in again doesn't register Quark a second time)."""
    data = store.load()
    return data["accounts"].get(data.get("active") or "")


def first_use_notice(store: CredentialStore | None = None) -> str | None:
    """The one-time "You're using your ChatGPT plan" notice the UI guidelines ask for; None
    once it has been shown for the active account."""
    store = store or CredentialStore()
    with store.locked():
        data = store.load()
        client_id = data.get("active")
        if not client_id or client_id in (data.get("welcomed") or []):
            return None
        data.setdefault("welcomed", []).append(client_id)
        store.save(data)
    return (
        "You're using your ChatGPT plan: Quark's requests count toward its usage limits. "
        f"Manage usage: {USAGE_URL}"
    )


# --- tokens at run time ---------------------------------------------------------------


def _needs_refresh(record: dict, now: float) -> bool:
    return float(record.get("expires_at") or 0) - now < REFRESH_MARGIN


def access_token(store: CredentialStore | None = None, http: httpx.Client | None = None, force: bool = False) -> str:
    """The active account's access token, refreshed first if it is about to expire (or
    `force`, after the API said it no longer works)."""
    store = store or CredentialStore()
    record = store.active()
    if not record:
        raise ChatGPTAuthError("not signed in with ChatGPT: run `quark login chatgpt` on this computer")
    if PLAN_SCOPE not in (record.get("scopes") or []):
        raise ChatGPTAuthError(
            "plan use isn't allowed for this ChatGPT sign-in: run `quark login chatgpt` and allow it"
        )
    if not force and not _needs_refresh(record, time.time()):
        return record["access_token"]
    stale = record["access_token"]
    with store.locked():
        # Another process may have refreshed while this one waited for the lock.
        data = store.load()
        record = data["accounts"].get(data.get("active") or "")
        if not record or not record.get("access_token"):
            raise ChatGPTAuthError("not signed in with ChatGPT: run `quark login chatgpt` on this computer")
        if not _needs_refresh(record, time.time()) and (not force or record["access_token"] != stale):
            return record["access_token"]
        if not record.get("refresh_token"):
            raise ChatGPTAuthError("this ChatGPT sign-in has expired: run `quark login chatgpt` again")
        own_http = http is None
        client = http or httpx.Client(timeout=HTTP_TIMEOUT, follow_redirects=False)
        try:
            metadata = _discovery(client)
            try:
                payload = _token_form(
                    client,
                    metadata,
                    {
                        "grant_type": "refresh_token",
                        "client_id": record["client_id"],
                        "refresh_token": record["refresh_token"],
                        "resource": API_BASE,
                    },
                )
            except ChatGPTAuthError as exc:
                code = getattr(exc, "code", None)
                if code in DEAD_REFRESH_CODES:
                    for key in ("access_token", "refresh_token"):
                        record.pop(key, None)
                    store.save(data)
                    raise ChatGPTAuthError("your ChatGPT sign-in ended: run `quark login chatgpt` again") from None
                raise
        finally:
            if own_http:
                client.close()
        now = time.time()
        record.update(
            access_token=payload["access_token"],
            refresh_token=payload.get("refresh_token") or record.get("refresh_token"),
            expires_in=int(payload.get("expires_in") or 3600),
            expires_at=now + int(payload.get("expires_in") or 3600),
            earliest_refresh_at=payload.get("earliest_refresh_at"),
            saved_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        )
        if payload.get("scope"):
            record["scopes"] = _scopes_of(payload)
        if payload.get("id_token"):
            record["id_token"] = payload["id_token"]
        store.save(data)
        return record["access_token"]


def logout(store: CredentialStore | None = None, http: httpx.Client | None = None) -> tuple[bool, bool]:
    """Revokes the active account's refresh token and clears its tokens (keeping its
    registration and this host's id for a later sign-in). Returns (was signed in, revocation
    confirmed)."""
    store = store or CredentialStore()
    with store.locked():
        data = store.load()
        record = data["accounts"].get(data.get("active") or "")
        if not record or not (record.get("access_token") or record.get("refresh_token")):
            return False, True
        confirmed = not record.get("refresh_token")
        if record.get("refresh_token"):
            own_http = http is None
            client = http or httpx.Client(timeout=HTTP_TIMEOUT, follow_redirects=False)
            try:
                metadata = _discovery(client)
                for attempt in range(3):
                    try:
                        response = client.post(
                            metadata["revocation_endpoint"],
                            data={
                                "token": record["refresh_token"],
                                "token_type_hint": "refresh_token",
                                "client_id": record["client_id"],
                            },
                        )
                    except httpx.TransportError:
                        response = None
                    if response is not None and response.status_code == 200:
                        confirmed = True
                        break
                    if response is not None and response.status_code < 500:
                        break
                    time.sleep(0.5 * 2**attempt)
            except (httpx.HTTPError, ValueError, KeyError, ChatGPTAuthError):
                confirmed = False
            finally:
                if own_http:
                    client.close()
        for key in ("access_token", "refresh_token", "id_token"):
            record.pop(key, None)
        store.save(data)
        return True, confirmed


def status(store: CredentialStore | None = None) -> dict:
    store = store or CredentialStore()
    record = store.active()
    if not record:
        return {"signed_in": False}
    return {
        "signed_in": True,
        "email": record.get("email"),
        "plan_use": PLAN_SCOPE in (record.get("scopes") or []),
        "expires_at": record.get("expires_at"),
        "client_id": record.get("client_id"),
    }
