from __future__ import annotations

import httpx
import pytest

from quark.tools import web
from quark.tools.web import WebSearchTool, resolve_search_backend


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ("QUARK_SEARCH_BACKEND", "QUARK_BRAVE_API_KEY", "QUARK_SEARXNG_URL"):
        monkeypatch.delenv(var, raising=False)


def test_backend_defaults_to_duckduckgo_without_config():
    assert resolve_search_backend() == "duckduckgo"


def test_backend_autodetects_brave_then_searxng(monkeypatch):
    monkeypatch.setenv("QUARK_SEARXNG_URL", "http://localhost:8888")
    assert resolve_search_backend() == "searxng"
    monkeypatch.setenv("QUARK_BRAVE_API_KEY", "k")
    assert resolve_search_backend() == "brave"


def test_explicit_backend_wins_and_rejects_unknown(monkeypatch):
    monkeypatch.setenv("QUARK_BRAVE_API_KEY", "k")
    monkeypatch.setenv("QUARK_SEARCH_BACKEND", "duckduckgo")
    assert resolve_search_backend() == "duckduckgo"
    monkeypatch.setenv("QUARK_SEARCH_BACKEND", "google")
    with pytest.raises(ValueError):
        resolve_search_backend()


def test_duckduckgo_parses_results_and_unwraps_redirect(monkeypatch):
    page = (
        '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa">'
        "Título <b>uno</b></a>"
        '<a class="result__snippet" href="x">Resumen &amp; más</a>'
    )

    def fake_post(url, **kwargs):
        return httpx.Response(200, text=page, request=httpx.Request("POST", url))

    monkeypatch.setattr(web.httpx, "post", fake_post)
    out = WebSearchTool().run(query="algo")
    assert "1. Título uno" in out
    assert "https://example.com/a" in out
    assert "Resumen & más" in out


def test_searxng_uses_json_api(monkeypatch):
    monkeypatch.setenv("QUARK_SEARCH_BACKEND", "searxng")
    monkeypatch.setenv("QUARK_SEARXNG_URL", "http://localhost:8888/")
    seen = {}

    def fake_get(url, **kwargs):
        seen["url"] = url
        seen["params"] = kwargs["params"]
        body = {"results": [{"title": "T", "url": "https://x", "content": "C"}]}
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(web.httpx, "get", fake_get)
    out = WebSearchTool().run(query="hola")
    assert seen["url"] == "http://localhost:8888/search"
    assert seen["params"] == {"q": "hola", "format": "json"}
    assert "1. T" in out and "https://x" in out and "C" in out


def test_brave_sends_subscription_token(monkeypatch):
    monkeypatch.setenv("QUARK_SEARCH_BACKEND", "brave")
    monkeypatch.setenv("QUARK_BRAVE_API_KEY", "secreto")
    seen = {}

    def fake_get(url, **kwargs):
        seen["headers"] = kwargs["headers"]
        body = {"web": {"results": [{"title": "T", "url": "https://y", "description": "D"}]}}
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(web.httpx, "get", fake_get)
    out = WebSearchTool().run(query="hola")
    assert seen["headers"]["X-Subscription-Token"] == "secreto"
    assert "https://y" in out


def test_empty_query_and_network_error_return_messages(monkeypatch):
    assert WebSearchTool().run(query="   ").startswith("Error")

    def boom(url, **kwargs):
        raise httpx.ConnectError("no network")

    monkeypatch.setattr(web.httpx, "post", boom)
    assert "Error searching" in WebSearchTool().run(query="algo")
