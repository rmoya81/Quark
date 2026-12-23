"""Check every internal link of the built docs site.

Zensical (the docs builder) does not yet check anchors, so this script does:
for each page under the site folder it makes sure that every link to another
page of the site points to a file that exists and, when the link has a
``#fragment``, that the target page has an element with that id.  Links written
as ``https://rmoya81.github.io/Quark/...`` (used in README.md for cross-page
anchors) are checked too.

Usage: python scripts/check_docs_links.py [site]
Exits with status 1 and lists the broken links if there are any.
"""

from __future__ import annotations

import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

SITE_PREFIX = "/Quark/"
SITE_HOST = "rmoya81.github.io"
LOCAL_HOST = "site.invalid"


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        if tag == "a" and a.get("name"):
            self.ids.add(a["name"])
        url = a.get("href") if tag in ("a", "link") else a.get("src")
        if url:
            self.links.append(url)


def _target(root: Path, page: str, url: str) -> tuple[Path, str] | None:
    """Return (file, fragment) for an internal link, or None for an external one."""
    if url.startswith(("mailto:", "data:", "javascript:", "tel:")):
        return None
    full = urlparse(urljoin(f"https://{LOCAL_HOST}/{page}", url))
    path = full.path
    if full.netloc == SITE_HOST and path.startswith(SITE_PREFIX):
        path = "/" + path[len(SITE_PREFIX):]
    elif full.netloc != LOCAL_HOST:
        return None
    elif page == "404.html" and path.startswith(SITE_PREFIX):
        # The 404 page is served from any URL, so it links with absolute paths.
        path = "/" + path[len(SITE_PREFIX):]
    file = root / unquote(path.lstrip("/"))
    if path.endswith("/"):
        file = file / "index.html"
    return file, unquote(full.fragment)


def check(root: Path) -> list[str]:
    pages: dict[Path, _Page] = {}
    for html in sorted(root.rglob("*.html")):
        parser = _Page()
        parser.feed(html.read_text(encoding="utf-8"))
        pages[html.resolve()] = parser
    problems = []
    for html, parser in pages.items():
        page = html.relative_to(root.resolve()).as_posix()
        for url in parser.links:
            target = _target(root, page, url)
            if target is None:
                continue
            file, fragment = target
            file = file.resolve()
            if not file.exists():
                problems.append(f"{page}: {url} -> no such file")
            elif fragment and file.suffix == ".html" and fragment not in pages[file].ids:
                problems.append(f"{page}: {url} -> no such anchor")
    return problems


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else "site")
    if not (root / "index.html").exists():
        print(f"{root}/index.html not found: build the site first", file=sys.stderr)
        return 2
    problems = check(root)
    for p in problems:
        print(p)
    print(f"{len(problems)} broken link(s)" if problems else "All internal links OK")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
