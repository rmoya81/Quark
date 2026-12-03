from __future__ import annotations

import html
import os
import re
from typing import Any

import httpx

from .base import Tool

MAX_RESULTS = 8
TIMEOUT = 15.0
SNIPPET_CHARS = 300
BACKENDS = ("duckduckgo", "searxng", "brave")

_DDG_RESULT = re.compile(
    r'<a[^>]*class="result__a"[^>]*href="(?P<url>[^"]+)"[^>]*>(?P<title>.*?)</a>'
    r".*?"
    r'<a[^>]*class="result__snippet"[^>]*>(?P<snippet>.*?)</a>',
    re.DOTALL,
)
_TAGS = re.compile(r"<[^>]+>")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAGS.sub("", text))).strip()


def _ddg_url(href: str) -> str:
    # DuckDuckGo wraps every link in a redirect with the real destination in ?uddg=
    if "uddg=" in href:
        from urllib.parse import parse_qs, urlparse

        target = parse_qs(urlparse(html.unescape(href)).query).get("uddg")
        if target:
            return target[0]
    return html.unescape(href)


def _search_duckduckgo(query: str) -> list[dict[str, str]]:
    response = httpx.post(
        "https://html.duckduckgo.com/html/",
        data={"q": query},
        headers={"User-Agent": "Mozilla/5.0 (compatible; Quark)"},
        timeout=TIMEOUT,
        follow_redirects=True,
    )
    response.raise_for_status()
    results = []
    for match in _DDG_RESULT.finditer(response.text):
        results.append(
            {
                "title": _clean(match["title"]),
                "url": _ddg_url(match["url"]),
                "snippet": _clean(match["snippet"]),
            }
        )
        if len(results) >= MAX_RESULTS:
            break
    return results


def _search_searxng(query: str, base_url: str) -> list[dict[str, str]]:
    response = httpx.get(
        base_url.rstrip("/") + "/search",
        params={"q": query, "format": "json"},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return [
        {"title": item.get("title", ""), "url": item.get("url", ""), "snippet": item.get("content", "")}
        for item in response.json().get("results", [])[:MAX_RESULTS]
    ]


def _search_brave(query: str, api_key: str) -> list[dict[str, str]]:
    response = httpx.get(
        "https://api.search.brave.com/res/v1/web/search",
        params={"q": query, "count": MAX_RESULTS},
        headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return [
        {
            "title": _clean(item.get("title", "")),
            "url": item.get("url", ""),
            "snippet": _clean(item.get("description", "")),
        }
        for item in response.json().get("web", {}).get("results", [])[:MAX_RESULTS]
    ]


def resolve_search_backend() -> str:
    explicit = os.environ.get("QUARK_SEARCH_BACKEND", "").strip().lower()
    if explicit:
        if explicit not in BACKENDS:
            raise ValueError(f"QUARK_SEARCH_BACKEND must be one of: {', '.join(BACKENDS)}")
        return explicit
    if os.environ.get("QUARK_BRAVE_API_KEY"):
        return "brave"
    if os.environ.get("QUARK_SEARXNG_URL"):
        return "searxng"
    return "duckduckgo"


class WebSearchTool(Tool):
    name = "web_search"
    description = (
        "Searches the web and returns titles, URLs and snippets of results. "
        "Use it for current information or anything not in the workspace."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Search terms"},
        },
        "required": ["query"],
    }

    def run(self, query: str) -> str:
        query = (query or "").strip()
        if not query:
            return "Error: the query is empty."
        try:
            backend = resolve_search_backend()
            results = self._search(backend, query)
        except ValueError as exc:
            return f"Configuration error: {exc}"
        except httpx.HTTPError as exc:
            return f"Error searching with {backend}: {exc}"

        if not results:
            return f"No results for: {query}"
        lines = []
        for index, item in enumerate(results, start=1):
            snippet = item["snippet"][:SNIPPET_CHARS]
            lines.append(f"{index}. {item['title']}\n   {item['url']}\n   {snippet}")
        return "\n\n".join(lines)

    def _search(self, backend: str, query: str) -> list[dict[str, str]]:
        if backend == "searxng":
            base_url = os.environ.get("QUARK_SEARXNG_URL", "").strip()
            if not base_url:
                raise ValueError("QUARK_SEARXNG_URL is not set")
            return _search_searxng(query, base_url)
        if backend == "brave":
            api_key = os.environ.get("QUARK_BRAVE_API_KEY", "").strip()
            if not api_key:
                raise ValueError("QUARK_BRAVE_API_KEY is not set")
            return _search_brave(query, api_key)
        return _search_duckduckgo(query)
