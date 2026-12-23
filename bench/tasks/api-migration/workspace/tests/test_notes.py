import pytest

from notes.export import export_all, title_or_none, to_markdown
from notes.links import backlinks, resolve_links
from notes.search import search
from notes.tags import add_tag, tag_counts


def test_get_item(store):
    assert store.get_item("a").title == "Alpha"
    with pytest.raises(KeyError):
        store.get_item("nope")


def test_links(store):
    assert resolve_links(store, "a") == ["Beta", "(missing: zz)"]
    assert backlinks(store, "a") == ["b", "c"]


def test_search(store):
    assert search(store, "NOTE python") == ["a"]


def test_tags(store):
    assert tag_counts(store) == {"dev": 2, "py": 1}
    assert add_tag(store, "c", "new") is True
    assert store.get_item("c").tags == ["new"]
    assert add_tag(store, "nope", "x") is False


def test_export(store):
    assert to_markdown(store, "c") == "# Gamma\n"
    assert export_all(store).count("# ") == 3
    assert title_or_none(store, "b") == "Beta"
    assert title_or_none(store, "nope") is None
