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


WARNING_CHECKS = {"warns", "deprecated_call", "catch_warnings"}


def _checks_warning(node) -> bool:
    """`with pytest.warns(...)`, `pytest.deprecated_call()` or `warnings.catch_warnings()`."""
    for item in node.items:
        call = item.context_expr
        func = getattr(call, "func", None)
        name = getattr(func, "attr", None) or getattr(func, "id", None)
        if name in WARNING_CHECKS:
            return True
    return False


def _get_item_calls(path, allow_in_warning_checks: bool) -> list[int]:
    """Lines calling .get_item(), except (in tests) inside a block that checks its warning:
    a test of the deprecated alias is what the task asks to keep working."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    lines = []

    def visit(node, guarded):
        if isinstance(node, (ast.With, ast.AsyncWith)) and _checks_warning(node):
            guarded = True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get_item":
            if not (allow_in_warning_checks and guarded):
                lines.append(node.lineno)
        for child in ast.iter_child_nodes(node):
            visit(child, guarded)

    visit(tree, False)
    return lines


def test_no_caller_uses_get_item():
    offenders = []
    for folder in ("notes", "tests"):
        for path in (ROOT / folder).rglob("*.py"):
            if path.name == "storage.py":
                continue
            for line in _get_item_calls(path, allow_in_warning_checks=folder == "tests"):
                offenders.append(f"{path.relative_to(ROOT)}:{line}")
    assert offenders == []


def test_try_except_keyerror_removed():
    # Catching KeyError around get_item is replaced by fetch's default. Raising KeyError where
    # the old code raised it (a missing note in to_markdown) is fine: behaviour must not change.
    for path in (ROOT / "notes").rglob("*.py"):
        if path.name == "storage.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.type is not None:
                names = {getattr(n, "id", None) for n in ast.walk(node.type)}
                assert "KeyError" not in names, f"{path.name}:{node.lineno} still catches KeyError"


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
