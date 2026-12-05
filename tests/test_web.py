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


# --- web_fetch ---------------------------------------------------------------

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from quark.tools.web import WebFetchTool, html_to_markdown


class _PageHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):  # noqa: N802
        pages = {
            "/page": ("text/html; charset=utf-8", (
                "<html><head><title>Hola</title><style>x{}</style></head><body>"
                "<nav>menu</nav><main><h1>Título</h1><p>Texto con <a href='/otra'>enlace</a>.</p>"
                + "<p>" + "relleno " * 40 + "</p></main><footer>pie</footer></body></html>"
            ).encode()),
            "/data": ("application/json", b'{"a": [1, 2]}'),
            "/long": ("text/plain", b"x" * 50_000),
            "/image": ("image/png", b"\x89PNG"),
        }
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/page")
            self.end_headers()
            return
        if self.path not in pages:
            self.send_response(404)
            self.end_headers()
            return
        content_type, body = pages[self.path]
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setenv("QUARK_WEB_FETCH_ALLOW_PRIVATE", "1")
    server = HTTPServer(("127.0.0.1", 0), _PageHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_web_fetch_converts_html_to_markdown_and_keeps_main_content(site):
    result = WebFetchTool().run(f"{site}/redirect")
    assert f"URL: {site}/page" in result
    assert "Title: Hola" in result
    assert "# Título" in result
    assert f"[enlace]({site}/otra)" in result
    assert "menu" not in result and "pie" not in result and "x{}" not in result
    assert "untrusted" in result


def test_web_fetch_pretty_prints_json_and_pages_long_text(site):
    assert '"a": [\n    1,' in WebFetchTool().run(f"{site}/data")
    first = WebFetchTool().run(f"{site}/long")
    assert "offset=40000" in first
    rest = WebFetchTool().run(f"{site}/long", offset=40_000)
    assert "more characters" not in rest and rest.count("x") >= 10_000


def test_web_fetch_rejects_binary_bad_urls_and_errors(site):
    assert "unsupported content type" in WebFetchTool().run(f"{site}/image")
    assert "404" in WebFetchTool().run(f"{site}/missing")
    assert "http:// or https://" in WebFetchTool().run("file:///etc/passwd")
    assert WebFetchTool().run("  ").startswith("Error")


def test_web_fetch_blocks_private_addresses_by_default(monkeypatch):
    monkeypatch.delenv("QUARK_WEB_FETCH_ALLOW_PRIVATE", raising=False)
    for url in ("http://127.0.0.1:9/", "http://169.254.169.254/latest/meta-data", "http://localhost/"):
        assert "non-public address" in WebFetchTool().run(url)


def test_html_to_markdown_lists_code_and_tables():
    title, text = html_to_markdown(
        "<title>T</title><ul><li>uno<ul><li>dos</li></ul></li></ul><ol><li>a</li><li>b</li></ol>"
        "<pre>def f():\n    return 1</pre><table><tr><th>A</th><td>1</td></tr></table>",
        "https://ex.com/",
    )
    assert title == "T"
    assert "- uno\n  - dos" in text
    assert "1. a\n2. b" in text
    assert "```\ndef f():\n    return 1\n```" in text
    assert "| A | 1 |" in text
