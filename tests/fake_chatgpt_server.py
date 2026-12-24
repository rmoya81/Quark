"""A local stand-in for OpenAI's sign-in server and the Responses API as "Sign in with ChatGPT"
uses them (developers.openai.com/siwc/token-sharing-open-source), strict about what the docs
require, so the tests catch a request the real service would refuse. It plays the user too:
opening the authorize address "approves" Quark at once (or declines, see `decline`).

Runnable by hand for an end-to-end try of the real `quark` command:
    python tests/fake_chatgpt_server.py   # prints the two variables to export
"""

from __future__ import annotations

import base64
import hashlib
import itertools
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

# A throwaway 2048-bit RSA key made for these tests only (openssl genrsa); e = 65537.
N = int(
    "aaf474dbc2e26bbf02a5bf219022f892ff56596c71cd52ed2c309d8fcf7c1ede994c1be9e87e933dda10a7ea759d97dc"
    "b807acbbc132cd5e4eaefd0b3217557d00ceff41f4b0e8738c20eecf89b8f92d2e8ab7ec010d11fe4b2d20a465e4a9cf"
    "61ebd0e54d81d4c22b5c59cc49f0952742178b2d6921a35a4d38ff00b81ea8978e7f926d36742df6e329afe9b0945810"
    "e560d49c60b73832bd89d655160a951c55f0a635185f1204b475050631deba1861044692dc1532c33e83a05b2b182658"
    "8f1ef4b2a69115d574adb953e2d7304eee61511af7e88149575f50be831bb3d6064a7ea7b78b4e32fb5c02649d90de5b"
    "229ce91e631fad711533c36338b87fa9",
    16,
)
D = int(
    "42daedf6617d05b101da8ae817c3ad5d6350c410e6626b2b486c4cba0864dc77a610bf1bd729e4f03bdee6a408d21429"
    "23a910b2ae67ed2b93eed813b047b2cd7b6af825358997a654672ead6809381d24c5e80e7a0cbffc282f2244587ab7b3"
    "dbf20a541a5f0b32d21d401ae5d199aaec2c63e7e2e4de4abac76ee63b9af5c8078435cba08a4b5d2db032e2d6bcde5c"
    "2319ba54a1235a1d3403e7ea135e55741de1eea4d22117f209d3dc6f79655e47ec14e800c14350c2550a841862067da4"
    "a05ce8e54a15c2bb8b5963177cf5465c910e53f9dd1c67be673baf1d11673bfb359525d5266db961d0694fdeef6950fa"
    "beee193960d1fd740a4a17731d470397",
    16,
)
KID = "quark-test-key"
SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
FORBIDDEN_FIELDS = {
    "background", "conversation", "max_output_tokens", "max_tool_calls", "metadata", "moderation",
    "multi_agent", "prompt", "prompt_cache_retention", "safety_identifier", "temperature",
    "top_logprobs", "top_p", "truncation", "user", "previous_response_id",
}
PLAN_SCOPE = "chatgpt.tokens.use.direct"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def sign_jwt(claims: dict, key_n: int = N, key_d: int = D) -> str:
    head = b64url(json.dumps({"alg": "RS256", "kid": KID, "typ": "JWT"}).encode())
    body = b64url(json.dumps(claims).encode())
    signed = f"{head}.{body}".encode()
    size = (key_n.bit_length() + 7) // 8
    digest = SHA256_DIGEST_INFO + hashlib.sha256(signed).digest()
    em = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    sig = pow(int.from_bytes(em, "big"), key_d, key_n).to_bytes(size, "big")
    return f"{head}.{body}.{b64url(sig)}"


def jwk() -> dict:
    return {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": KID,
            "n": b64url(N.to_bytes(256, "big")), "e": b64url((65537).to_bytes(3, "big"))}


class FakeChatGPT:
    def __init__(self):
        self.decline_plan = False  # the user unticks plan use on the consent screen
        self.deny = False  # the user presses Cancel
        self.access_ttl = 3600
        self.usage_limit = False  # /v1/responses answers 429 subscription_sharing_usage_limit_exceeded
        self.fail_mid_stream = None  # an error code sent as response.failed after some text
        self.replies: list[dict] = []  # scripted answers, see _answer()
        self.models = [
            {"slug": "gpt-test-large", "display_name": "GPT Test Large", "visibility": "list"},
            {"slug": "gpt-test-hidden", "display_name": "Hidden", "visibility": "hide"},
            {"slug": "gpt-test-small", "display_name": "GPT Test Small", "visibility": "list"},
        ]
        self.pending: dict[str, dict] = {}  # code -> authorize request
        self.clients: dict[str, dict] = {}  # issued client id -> {"sub", "host"}
        self.access: dict[str, dict] = {}  # access token -> {"client_id", "exp", "scope"}
        self.refresh: dict[str, dict] = {}  # live refresh token -> {"client_id", "scope"}
        self.spent_refresh: set[str] = set()
        self.revoked: list[str] = []
        self.authorize_requests: list[dict] = []
        self.token_requests: list[dict] = []
        self.responses_requests: list[dict] = []
        self.errors: list[str] = []  # what a strict server would have refused
        self.ids = itertools.count(1)
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _json(self, status, payload, headers=None):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                owner._get(self)

            def do_POST(self):  # noqa: N802
                owner._post(self)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    @property
    def api(self) -> str:
        return self.url + "/v1"

    # -- sign-in ------------------------------------------------------------------

    def _get(self, h):
        parsed = urlparse(h.path)
        if parsed.path == "/.well-known/openid-configuration":
            return h._json(200, {
                "issuer": self.url,
                "authorization_response_iss_parameter_supported": True,
                "authorization_endpoint": self.url + "/api/accounts/authorize",
                "token_endpoint": self.url + "/api/accounts/oauth/token",
                "revocation_endpoint": self.url + "/api/accounts/oauth/revoke",
                "jwks_uri": self.url + "/.well-known/jwks.json",
                "id_token_signing_alg_values_supported": ["RS256"],
            })
        if parsed.path == "/.well-known/jwks.json":
            return h._json(200, {"keys": [jwk()]})
        if parsed.path == "/api/accounts/authorize":
            return self._authorize(h, {k: v[0] for k, v in parse_qs(parsed.query).items()})
        if parsed.path == "/v1/models":
            if not self._authorized(h):
                return h._json(401, {"error": {"code": "invalid_api_key", "message": "bad token"}})
            return h._json(200, {"models": self.models})
        h._json(404, {"error": "not found"})

    def _authorize(self, h, q):
        self.authorize_requests.append(q)
        problems = []
        redirect = q.get("redirect_uri", "")
        r = urlparse(redirect)
        if r.scheme != "http" or r.hostname != "127.0.0.1" or r.path != "/auth/callback":
            problems.append(f"redirect_uri {redirect!r} must be http://127.0.0.1:<port>/auth/callback")
        for name in ("state", "nonce", "code_challenge", "ext_agent_host_id"):
            if not q.get(name):
                problems.append(f"missing {name}")
        if q.get("code_challenge_method") != "S256":
            problems.append("code_challenge_method must be S256")
        if q.get("response_type") != "code":
            problems.append("response_type must be code")
        if q.get("resource") != "https://api.openai.com/v1":
            problems.append("resource must be https://api.openai.com/v1")
        scopes = set(q.get("scope", "").split())
        wanted = {"openid", "profile", "email", "offline_access", "resource.invoke", PLAN_SCOPE}
        if not wanted <= scopes:
            problems.append(f"scope misses {sorted(wanted - scopes)}")
        host = q.get("ext_agent_host_id", "")
        if not host.startswith(("urn:uuid:", "urn:ietf:params:oauth:jwk-thumbprint:", "did:key:")):
            problems.append("ext_agent_host_id has an unaccepted format")
        client_id = q.get("client_id")
        if client_id == "dynamic_agent_client":
            if not q.get("agent_name_hint"):
                problems.append("agent_name_hint is required on first registration")
        elif client_id in self.clients:
            if q.get("agent_name_hint"):
                problems.append("agent_name_hint must be omitted on reauthorization")
        else:
            problems.append(f"unknown client_id {client_id!r}")
        if problems:
            self.errors.extend(problems)
            return h._json(400, {"error": {"code": "invalid_authorize_client", "message": "; ".join(problems)}})
        params = {"state": q["state"], "iss": self.url}
        if self.deny:
            params["error"] = "access_denied"
        else:
            if client_id == "dynamic_agent_client":
                client_id = f"oaiapp_test{next(self.ids)}"
                self.clients[client_id] = {"sub": "user-sub-1", "host": host}
                params["client_id"] = client_id
            granted = sorted(scopes - ({PLAN_SCOPE} if self.decline_plan else set()))
            code = secrets.token_urlsafe(16)
            self.pending[code] = {**q, "client_id": client_id, "granted": " ".join(granted)}
            params["code"] = code
            params["scope"] = " ".join(granted)
        h.send_response(302)
        h.send_header("Location", redirect + "?" + urlencode(params))
        h.send_header("Content-Length", "0")
        h.end_headers()

    def _form(self, h) -> dict:
        length = int(h.headers.get("Content-Length") or 0)
        return {k: v[0] for k, v in parse_qs(h.rfile.read(length).decode()).items()}

    def _issue(self, client_id: str, scope: str, nonce: str | None) -> dict:
        access = "at-" + secrets.token_urlsafe(12)
        refresh = "rt-" + secrets.token_urlsafe(12)
        self.access[access] = {"client_id": client_id, "exp": time.time() + self.access_ttl, "scope": scope}
        self.refresh[refresh] = {"client_id": client_id, "scope": scope}
        now = int(time.time())
        claims = {"iss": self.url, "aud": client_id, "sub": self.clients[client_id]["sub"],
                  "email": "someone@example.com", "iat": now, "exp": now + 3600}
        if nonce:
            claims["nonce"] = nonce
        return {"access_token": access, "refresh_token": refresh, "id_token": sign_jwt(claims),
                "token_type": "Bearer", "expires_in": self.access_ttl, "scope": scope,
                "earliest_refresh_at": now}

    def _post(self, h):
        parsed = urlparse(h.path)
        if parsed.path == "/api/accounts/oauth/token":
            form = self._form(h)
            self.token_requests.append(form)
            if form.get("client_secret"):
                self.errors.append("no client secret is expected")
            if form.get("grant_type") == "authorization_code":
                pending = self.pending.pop(form.get("code", ""), None)
                if not pending:
                    return h._json(400, {"error": "invalid_grant"})
                verifier = form.get("code_verifier", "")
                challenge = b64url(hashlib.sha256(verifier.encode()).digest())
                problems = []
                if challenge != pending["code_challenge"]:
                    problems.append("PKCE verifier doesn't match")
                if form.get("redirect_uri") != pending["redirect_uri"]:
                    problems.append("redirect_uri differs from the authorize request")
                if form.get("client_id") != pending["client_id"]:
                    problems.append("code exchanged with a different client_id")
                if form.get("resource") != "https://api.openai.com/v1":
                    problems.append("resource missing on code exchange")
                if problems:
                    self.errors.extend(problems)
                    return h._json(400, {"error": "invalid_grant", "error_description": "; ".join(problems)})
                return h._json(200, self._issue(pending["client_id"], pending["granted"], pending.get("nonce")))
            if form.get("grant_type") == "refresh_token":
                token = form.get("refresh_token", "")
                if token in self.spent_refresh:
                    return h._json(400, {"error": "refresh_token_reused"})
                entry = self.refresh.pop(token, None)
                if not entry or entry["client_id"] != form.get("client_id"):
                    return h._json(400, {"error": "invalid_grant"})
                if form.get("resource") != "https://api.openai.com/v1":
                    self.errors.append("resource missing on refresh")
                self.spent_refresh.add(token)
                issued = self._issue(entry["client_id"], entry["scope"], None)
                issued.pop("id_token")
                issued.pop("scope")
                return h._json(200, issued)
            return h._json(400, {"error": "unsupported_grant_type"})
        if parsed.path == "/api/accounts/oauth/revoke":
            form = self._form(h)
            self.revoked.append(form.get("token", ""))
            self.refresh.pop(form.get("token", ""), None)
            h.send_response(200)
            h.send_header("Content-Length", "0")
            h.end_headers()
            return
        if parsed.path == "/v1/responses":
            return self._responses(h)
        h._json(404, {"error": "not found"})

    # -- API ------------------------------------------------------------------------

    def _authorized(self, h) -> dict | None:
        auth = h.headers.get("Authorization", "")
        entry = self.access.get(auth.removeprefix("Bearer "))
        if not entry or entry["exp"] < time.time():
            return None
        return entry

    def _responses(self, h):
        length = int(h.headers.get("Content-Length") or 0)
        body = json.loads(h.rfile.read(length) or b"{}")
        self.responses_requests.append(body)
        entry = self._authorized(h)
        if not entry:
            return h._json(401, {"error": {"code": "invalid_api_key", "message": "Incorrect API key provided"}})
        if PLAN_SCOPE not in entry["scope"].split():
            return h._json(403, {"error": {"code": "chatpass_v2_scope_not_authorized", "message": "no plan scope"}})
        problems = []
        if body.get("store") is not False:
            problems.append("store must be false")
        if body.get("stream") is not True:
            problems.append("stream must be true")
        bad = FORBIDDEN_FIELDS & set(body)
        if bad:
            problems.append(f"unsupported fields {sorted(bad)}")
        if not isinstance(body.get("input"), list):
            problems.append("input must be an array")
        for item in body.get("input") or []:
            if item.get("role") == "system" or item.get("type") == "message" and item.get("role") == "system":
                problems.append("system items are rejected; use instructions")
            if item.get("type") not in (None, "message", "function_call", "function_call_output"):
                problems.append(f"unexpected input item {item.get('type')}")
        for tool in body.get("tools") or []:
            if tool.get("type") != "function":
                problems.append(f"tool type {tool.get('type')} unsupported")
        if body.get("model") not in {m["slug"] for m in self.models if m["visibility"] == "list"}:
            problems.append(f"model {body.get('model')!r} isn't in the plan")
        if problems:
            self.errors.extend(problems)
            return h._json(400, {"error": {"code": "subscription_sharing_unsupported_capability",
                                           "param": "body", "message": "; ".join(problems)}})
        if self.usage_limit:
            return h._json(429, {"error": {"code": "subscription_sharing_usage_limit_exceeded",
                                           "message": "Usage limit reached"}})
        events = self._answer(body)
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("Connection", "close")
        h.end_headers()
        for event in events:
            h.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
            h.wfile.flush()
        h.close_connection = True

    def _answer(self, body: dict) -> list[dict]:
        """The next scripted reply: {"text": ...} or {"call": name, "arguments": {...}}; with no
        script, echoes the last user text."""
        reply = self.replies.pop(0) if self.replies else None
        if reply is None:
            last = next((i for i in reversed(body["input"]) if i.get("role") == "user"), {})
            content = last.get("content")
            text = content if isinstance(content, str) else " ".join(p.get("text", "") for p in content or [])
            reply = {"text": f"echo: {text}"}
        events: list[dict] = [{"type": "response.created", "response": {"id": "resp_1", "status": "in_progress"}}]
        if "call" in reply:
            args = json.dumps(reply["arguments"])
            item = {"type": "function_call", "id": "fc_1", "call_id": f"call_{next(self.ids)}",
                    "name": reply["call"], "arguments": ""}
            events.append({"type": "response.output_item.added", "output_index": 0, "item": item})
            for i in range(0, len(args), 7):
                events.append({"type": "response.function_call_arguments.delta", "item_id": "fc_1",
                               "output_index": 0, "delta": args[i:i + 7]})
            events.append({"type": "response.output_item.done", "output_index": 0,
                           "item": {**item, "arguments": args, "status": "completed"}})
        else:
            text = reply["text"]
            events.append({"type": "response.output_item.added", "output_index": 0,
                           "item": {"type": "message", "id": "msg_1", "role": "assistant", "content": []}})
            for i in range(0, len(text), 5):
                events.append({"type": "response.output_text.delta", "item_id": "msg_1", "output_index": 0,
                               "content_index": 0, "delta": text[i:i + 5]})
            if self.fail_mid_stream:
                events.append({"type": "response.failed", "response": {"status": "failed", "error": {
                    "code": self.fail_mid_stream, "message": "limit"}}})
                return events
        events.append({"type": "response.completed", "response": {
            "id": "resp_1", "status": "completed",
            "usage": {"input_tokens": 120, "output_tokens": 30, "input_tokens_details": {"cached_tokens": 100}}}})
        return events


if __name__ == "__main__":
    with FakeChatGPT() as fake:
        print(f"export QUARK_CHATGPT_ISSUER={fake.url}")
        print(f"export QUARK_CHATGPT_API_BASE={fake.api}")
        print("Ctrl+C to stop.", flush=True)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
