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
