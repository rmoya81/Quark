import ast
import warnings
from pathlib import Path

import pytest

from notes import Note, Store
from notes.export import title_or_none, to_markdown
from notes.links import backlinks, resolve_links
from notes.search import search
from notes.tags import add_tag, tag_counts

ROOT = Path(__file__).resolve().parent.parent


def _store():
    s = Store()
    s.put(Note("a", "Alpha", "first note about python", ["dev", "py"], ["b", "zz"]))
    s.put(Note("b", "Beta", "second note", ["dev"], ["a"]))
    return s


def _calls(path, name):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == name]


def test_no_caller_uses_get_item():
    offenders = []
    for folder in ("notes", "tests"):
        for path in (ROOT / folder).rglob("*.py"):
            if path.name == "storage.py":
                continue
            if _calls(path, "get_item"):
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_try_except_keyerror_removed():
    for path in (ROOT / "notes").rglob("*.py"):
        if path.name == "storage.py":
            continue
        assert "KeyError" not in path.read_text(encoding="utf-8"), path.name


def test_fetch():
    s = _store()
    assert s.fetch("a").title == "Alpha"
    assert s.fetch("nope") is None
    sentinel = object()
    assert s.fetch("nope", sentinel) is sentinel
    assert s.fetch("nope", default=3) == 3


def test_get_item_deprecated_but_working():
    s = _store()
    with pytest.warns(DeprecationWarning, match="fetch"):
        assert s.get_item("a").title == "Alpha"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(KeyError):
            s.get_item("nope")


def test_behaviour_unchanged():
    s = _store()
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        assert resolve_links(s, "a") == ["Beta", "(missing: zz)"]
        assert backlinks(s, "a") == ["b"]
        assert search(s, "note second") == ["b"]
        assert tag_counts(s) == {"dev": 2, "py": 1}
        assert add_tag(s, "nope", "x") is False
        assert add_tag(s, "b", "new") is True
        assert title_or_none(s, "nope") is None
        assert to_markdown(s, "b") == "# Beta\n\nsecond note\n\nTags: #dev, #new\n"
