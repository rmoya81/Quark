"""The interface's words in desktop/src/i18n (English, Spanish, Catalan): the three files agree,
and the components don't show English text without going through t()."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "desktop" / "src"
LANGS = ("en", "es", "ca")
PLURAL = re.compile(r"_(zero|one|two|few|many|other)$")


def load(lang: str) -> dict[str, str]:
    return json.loads((SRC / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))


def placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", text))


@pytest.mark.parametrize("lang", LANGS[1:])
def test_same_keys_as_english(lang):
    english, other = load("en"), load(lang)
    assert sorted(set(english) - set(other)) == [], f"missing in {lang}.json"
    assert sorted(set(other) - set(english)) == [], f"only in {lang}.json"


@pytest.mark.parametrize("lang", LANGS[1:])
def test_same_placeholders(lang):
    english, other = load("en"), load(lang)
    for key, text in english.items():
        assert placeholders(other[key]) == placeholders(text), f"{lang}.json {key}: {other[key]!r}"


def test_plural_keys_have_other_form():
    for lang in LANGS:
        texts = load(lang)
        for key in texts:
            match = PLURAL.search(key)
            if match:
                assert f"{key[: match.start()]}_other" in texts, f"{lang}.json {key} without _other"


def test_every_key_used_exists():
    english = load("en")
    used = set()
    for path in list(SRC.rglob("*.svelte")) + list(SRC.rglob("*.js")):
        used |= set(re.findall(r"""\bt\(\s*["']([\w.-]+)["']""", path.read_text(encoding="utf-8")))
    bases = {PLURAL.sub("", key) for key in english}
    missing = sorted(key for key in used if key not in english and key not in bases)
    assert missing == []


def markup(text: str) -> str:
    """A component without its <script> and <style>: what it puts on screen."""
    return re.sub(r"<(script|style)[^>]*>.*?</\1>", "", text, flags=re.S)


# Text a component may show as it is: names, symbols and keys, not sentences.
ALLOWED = {"Quark", "Esc", "Ctrl", "MCP", "QUARK.md", "main", "Duo"}


def looks_like_words(text: str) -> bool:
    """Two words in a row, or a capitalised one: language. Paths, commands and URLs aren't."""
    return bool(re.search(r"[A-Za-z]{2,}[,.]? [A-Za-z]{2,}|\b[A-Z][a-z]{2,}\b", text))


def test_components_show_no_english_without_t():
    found = []
    for path in sorted(SRC.rglob("*.svelte")):
        page = markup(path.read_text(encoding="utf-8"))
        while re.search(r"\{[^{}]*\}", page):  # expressions (t(...) and data), innermost first
            page = re.sub(r"\{[^{}]*\}", " ", page)
        page = re.sub(r"<!--.*?-->", "", page, flags=re.S)
        for node in re.findall(r">([^<>]+)<", page):
            if node.strip() not in ALLOWED and looks_like_words(node):
                found.append(f"{path.name}: {node.strip()!r}")
        for attr, value in re.findall(r'\b(title|placeholder|aria-label|alt)="([^"{]*)"', page):
            if value not in ALLOWED and looks_like_words(value):
                found.append(f"{path.name}: {attr}={value!r}")
    assert found == []


def test_scripts_toast_through_t():
    """A toast, a confirmation or an error shown to the person takes its words from t()."""
    found = []
    for path in sorted(list(SRC.rglob("*.svelte")) + list(SRC.rglob("*.js"))):
        if path.name in ("panels.js",):  # messages to a plugin's page, for its author
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.search(r"""\b(toast|confirmAction|system)\(\s*[`"'][A-Za-z]""", line):
                found.append(f"{path.name}: {line.strip()}")
    assert found == []


# --- texts Quark writes in English (errors, notices, command results), translated on the screen
# by serverText() in desktop/src/lib/i18n.svelte.js from desktop/src/i18n/server.json.

QUARK = Path(__file__).resolve().parent.parent / "quark"


def server_catalog() -> list[list[str]]:
    return json.loads((SRC / "i18n" / "server.json").read_text(encoding="utf-8"))


def catalog_pattern(english: str) -> re.Pattern:
    """The same regular expression serverText() builds."""
    parts = re.split(r"(\{\d+\})", english)
    return re.compile("".join(r"([\s\S]*?)" if re.fullmatch(r"\{\d+\}", p) else re.escape(p) for p in parts) + r"\Z")


def test_server_catalog_rows_agree():
    seen = set()
    for row in server_catalog():
        assert len(row) == 3, row
        english = row[0]
        assert english not in seen, f"twice: {english!r}"
        seen.add(english)
        slots = sorted(re.findall(r"\{\d+\}", english))
        for other in row[1:]:
            assert sorted(re.findall(r"\{\d+\}", other)) == slots, f"{english!r} -> {other!r}"


def _template(node) -> str | None:
    import ast

    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "X" for v in node.values)
    return None


def _quark_messages() -> list[tuple[str, str]]:
    """Errors the core answers the screen with and notices it shows during a turn."""
    import ast

    found = []
    for name in ("server.py", "agent.py"):
        tree = ast.parse((QUARK / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            called = getattr(func, "id", None) or getattr(func, "attr", None)
            notice = called == "append" and "notices" in ast.unparse(func)
            if called in ("RequestError", "_notify") or notice:
                text = _template(node.args[0])
                if text and re.search(r"[A-Za-z]{2,} [A-Za-z]{2,}", text):
                    found.append((f"{name}:{node.lineno}", text))
    return found


def test_quark_messages_are_translated():
    generic = {"Error: {1}", "Usage: {1}"}
    patterns = [catalog_pattern(row[0]) for row in server_catalog() if row[0] not in generic]
    missing = [f"{where}: {text!r}" for where, text in _quark_messages() if not any(p.match(text) for p in patterns)]
    assert missing == [], "add these to desktop/src/i18n/server.json:\n" + "\n".join(missing)
