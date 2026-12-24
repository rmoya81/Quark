"""Sign in with ChatGPT (quark/chatgpt_auth.py) and the "chatgpt" provider, against a strict
local stand-in for OpenAI (tests/fake_chatgpt_server.py)."""

from __future__ import annotations

import json
import os
import stat
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from fake_chatgpt_server import FakeChatGPT, sign_jwt  # noqa: E402

from quark import chatgpt_auth  # noqa: E402
from quark.chatgpt_auth import ChatGPTAuthError, CredentialStore  # noqa: E402
from quark.message import Message, ToolCall  # noqa: E402
from quark.providers import get_provider  # noqa: E402
from quark.providers.base import ProviderError  # noqa: E402
from quark.providers.chatgpt import ChatGPTPlanProvider, _to_input  # noqa: E402
from quark.tools.base import ToolSpec  # noqa: E402


def browser(url: str) -> None:
    """The user's browser: follows the authorize address back to Quark's loopback listener."""
    threading.Thread(target=lambda: httpx.get(url, follow_redirects=True, timeout=10), daemon=True).start()


@pytest.fixture
def fake(monkeypatch):
    with FakeChatGPT() as server:
        monkeypatch.setenv("QUARK_CHATGPT_ISSUER", server.url)
        monkeypatch.setenv("QUARK_CHATGPT_API_BASE", server.api)
        yield server
    assert not server.errors, server.errors


@pytest.fixture
def store(tmp_path):
    return CredentialStore(tmp_path / "chatgpt-auth.json")


def sign_in(store, **kwargs):
    return chatgpt_auth.login(store=store, open_browser=browser, say=lambda _: None, timeout=10, port=0, **kwargs)


def test_first_sign_in_registers_quark_and_saves_credentials(fake, store):
    record = sign_in(store)
    first = fake.authorize_requests[0]
    assert first["client_id"] == "dynamic_agent_client"
    assert first["agent_name_hint"] == "Quark"
    assert first["ext_agent_host_id"].startswith("urn:uuid:")
    assert record["client_id"].startswith("oaiapp_")
    assert record["email"] == "someone@example.com"
    assert "chatgpt.tokens.use.direct" in record["scopes"]
    exchange = fake.token_requests[0]
    assert exchange["client_id"] == record["client_id"]  # the issued id, not dynamic_agent_client
    if os.name != "nt":
        assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    saved = json.loads(store.path.read_text())
    assert saved["active"] == record["client_id"] and saved["host_id"] == first["ext_agent_host_id"]


def test_second_sign_in_reuses_the_registration_and_host(fake, store):
    first = sign_in(store)
    second = sign_in(store)
    again = fake.authorize_requests[1]
    assert again["client_id"] == first["client_id"]
    assert "agent_name_hint" not in again
    assert again["id_token_hint"] == first["id_token"]
    assert again["login_hint"] == "someone@example.com"
    assert again["ext_agent_host_id"] == fake.authorize_requests[0]["ext_agent_host_id"]
    assert second["client_id"] == first["client_id"]
    assert len(fake.clients) == 1


def test_new_account_registers_again(fake, store):
    first = sign_in(store)
    second = sign_in(store, new_account=True)
    assert fake.authorize_requests[1]["client_id"] == "dynamic_agent_client"
    assert second["client_id"] != first["client_id"]
    assert len(store.accounts()) == 2


def test_declined_sign_in(fake, store):
    fake.deny = True
    with pytest.raises(ChatGPTAuthError, match="declined"):
        sign_in(store)
    assert store.active() is None


def test_plan_use_declined_keeps_sign_in_but_refuses_requests(fake, store):
    fake.decline_plan = True
    with pytest.raises(ChatGPTAuthError, match="plan use wasn't allowed"):
        sign_in(store)
    with pytest.raises(ChatGPTAuthError, match="plan use isn't allowed"):
        chatgpt_auth.access_token(store)
    # Signing in again asks for consent again.
    fake.decline_plan = False
    sign_in(store)
    assert fake.authorize_requests[-1].get("prompt") == "consent"
    assert chatgpt_auth.access_token(store)


def test_a_forged_id_token_is_refused(fake, store, monkeypatch):
    real_issue = fake._issue

    def forged(*args, **kwargs):
        tokens = real_issue(*args, **kwargs)
        # Signed with another key (n and d of a different modulus): must fail the JWKS check.
        tokens["id_token"] = sign_jwt({"iss": fake.url, "sub": "x", "aud": "y", "exp": time.time() + 60},
                                       key_n=(1 << 2047) + 1155, key_d=3)
        return tokens

    monkeypatch.setattr(fake, "_issue", forged)
    with pytest.raises(ChatGPTAuthError, match="signature"):
        sign_in(store)
    assert store.active() is None


def test_state_mismatch_is_refused(fake, store):
    def tampering_browser(url):
        def go():
            r = httpx.get(url, follow_redirects=False, timeout=10)
            httpx.get(r.headers["location"].replace("state=", "state=x"), timeout=10)
        threading.Thread(target=go, daemon=True).start()

    with pytest.raises(ChatGPTAuthError, match="state"):
        chatgpt_auth.login(store=store, open_browser=tampering_browser, say=lambda _: None, timeout=10, port=0)


def test_paste_mode(fake, store):
    urls = []
    record = chatgpt_auth.login(
        store=store,
        open_browser=urls.append,
        paste=lambda: httpx.get(urls[0], follow_redirects=False).headers["location"],
        say=lambda _: None,
    )
    assert record["access_token"]


def test_refresh_rotates_and_is_serialized(fake, store):
    sign_in(store)
    record = store.active()
    record_data = json.loads(store.path.read_text())
    record_data["accounts"][record["client_id"]]["expires_at"] = time.time() + 10  # about to expire
    store.save(record_data)
    old_refresh = record["refresh_token"]
    results = []
    threads = [threading.Thread(target=lambda: results.append(chatgpt_auth.access_token(store))) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(results)) == 1  # one refresh, the others saw its result
    refreshes = [r for r in fake.token_requests if r["grant_type"] == "refresh_token"]
    assert len(refreshes) == 1 and refreshes[0]["refresh_token"] == old_refresh
    assert refreshes[0]["client_id"] == record["client_id"]
    assert store.active()["refresh_token"] != old_refresh


def test_dead_refresh_token_asks_to_sign_in_again(fake, store):
    sign_in(store)
    data = json.loads(store.path.read_text())
    entry = data["accounts"][data["active"]]
    fake.refresh.pop(entry["refresh_token"])
    fake.spent_refresh.add(entry["refresh_token"])
    entry["expires_at"] = 0
    store.save(data)
    with pytest.raises(ChatGPTAuthError, match="sign-in ended"):
        chatgpt_auth.access_token(store)
    assert store.active() is None


def test_logout_revokes_and_keeps_registration(fake, store):
    record = sign_in(store)
    assert chatgpt_auth.logout(store) == (True, True)
    assert fake.revoked == [record["refresh_token"]]
    assert store.active() is None
    assert chatgpt_auth.logout(store) == (False, True)
    sign_in(store)  # same registration again
    assert fake.authorize_requests[-1]["client_id"] == record["client_id"]


def test_first_use_notice_once(fake, store):
    sign_in(store)
    assert "You're using your ChatGPT plan" in chatgpt_auth.first_use_notice(store)
    assert chatgpt_auth.first_use_notice(store) is None


# --- provider ------------------------------------------------------------------------

READ = ToolSpec(name="read_file", description="Read a file", parameters={
    "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]})


def provider(store, model="gpt-test-large"):
    p = get_provider("chatgpt", api_key="", model=model)
    assert isinstance(p, ChatGPTPlanProvider)
    p.store = store
    return p


def test_models_are_the_plans_listed_ones_in_order(fake, store):
    sign_in(store)
    assert [m["id"] for m in provider(store).list_models()] == ["gpt-test-large", "gpt-test-small"]


def test_empty_model_picks_the_first_listed(fake, store):
    sign_in(store)
    p = provider(store, model="")
    p.complete([Message(role="user", content="hi")], [], "be brief")
    assert p.model == "gpt-test-large"


def test_text_and_tool_calls_round_trip(fake, store):
    sign_in(store)
    p = provider(store)
    fake.replies = [{"call": "read_file", "arguments": {"path": "a.txt"}}, {"text": "The file says hello."}]
    deltas = []
    first = p.complete([Message(role="user", content="what's in a.txt?")], [READ], "You are Quark.", deltas.append)
    assert first.tool_calls[0].name == "read_file" and first.tool_calls[0].arguments == {"path": "a.txt"}
    assert first.stop_reason == "tool_use"
    history = [
        Message(role="user", content="what's in a.txt?"),
        Message(role="assistant", content="", tool_calls=first.tool_calls),
        Message(role="tool", content="hello", tool_call_id=first.tool_calls[0].id, name="read_file"),
    ]
    second = p.complete(history, [READ], "You are Quark.", deltas.append)
    assert second.content == "The file says hello." and "".join(deltas) == "The file says hello."
    assert second.usage == {"input": 120, "output": 30, "cache_read": 100}
    sent = fake.responses_requests[-1]
    assert sent["instructions"] == "You are Quark."
    assert sent["tools"][0] == {"type": "function", "name": "read_file", "description": "Read a file",
                                "parameters": READ.parameters}
    kinds = [i.get("type") or i.get("role") for i in sent["input"]]
    assert kinds == ["user", "function_call", "function_call_output"]
    assert sent["input"][2]["call_id"] == sent["input"][1]["call_id"] == first.tool_calls[0].id


def test_images_go_as_input_image():
    items = _to_input([
        Message(role="user", content="look", images=[{"media_type": "image/png", "data": "AAAA"}]),
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c1", name="shot", arguments={})]),
        Message(role="tool", content="done", tool_call_id="c1", name="shot",
                images=[{"media_type": "image/png", "data": "BBBB"}]),
    ])
    assert items[0]["content"][1] == {"type": "input_image", "image_url": "data:image/png;base64,AAAA"}
    assert items[2] == {"type": "function_call_output", "call_id": "c1", "output": "done"}
    assert items[3]["role"] == "user" and items[3]["content"][1]["image_url"].endswith("BBBB")


def test_expired_token_is_refreshed_after_401(fake, store):
    sign_in(store)
    fake.access.clear()  # the server forgot the access token (revoked, rotated…)
    result = provider(store).complete([Message(role="user", content="hi")], [], "s")
    assert result.content == "echo: hi"
    assert any(r["grant_type"] == "refresh_token" for r in fake.token_requests)


def test_usage_limit_is_explained_with_the_usage_link(fake, store):
    sign_in(store)
    fake.usage_limit = True
    with pytest.raises(ProviderError, match="chatgpt.com/settings/usage"):
        provider(store).complete([Message(role="user", content="hi")], [], "s")
    assert len(fake.responses_requests) == 1  # not retried


def test_usage_limit_mid_stream(fake, store):
    sign_in(store)
    fake.fail_mid_stream = "subscription_sharing_usage_limit_exceeded"
    with pytest.raises(ProviderError, match="usage limit"):
        provider(store).complete([Message(role="user", content="hi")], [], "s", lambda _: None)


def test_not_signed_in(fake, store):
    with pytest.raises(ProviderError, match="quark login chatgpt"):
        provider(store).complete([Message(role="user", content="hi")], [], "s")


def test_effort_is_sent_as_reasoning(fake, store):
    sign_in(store)
    p = provider(store)
    p.set_effort("high")
    p.complete([Message(role="user", content="hi")], [], "s")
    assert fake.responses_requests[-1]["reasoning"] == {"effort": "high"}


def test_plan_usage_has_no_dollar_cost():
    from quark.pricing import session_usage_cost

    assert session_usage_cost({"chatgpt/gpt-4o": {"input": 1_000_000, "output": 1_000_000}}) is None
