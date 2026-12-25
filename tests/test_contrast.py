"""The web UI's text colours stay readable: WCAG AA (4.5:1) against every background
they sit on, in the dark and the light theme (desktop/src/app.css)."""

import re
from pathlib import Path

import pytest

CSS = (Path(__file__).resolve().parent.parent / "desktop" / "src" / "app.css").read_text(encoding="utf-8")
TEXT = ("text", "text-2", "muted", "faint", "accent-fg", "warn")
BACKGROUNDS = ("bg", "panel", "surface", "surface-2")


def _block(start: str) -> dict[str, str]:
    i = CSS.index(start)
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})\b", CSS[i : CSS.index("\n}", i)]))


def _luminance(colour: str) -> float:
    def channel(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def _ratio(a: str, b: str) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


BASE = _block(":root {")
THEMES = {
    "dark": {**BASE, **_block(':root,\n:root[data-theme="dark"] {')},
    "light": {**BASE, **_block(':root,\n:root[data-theme="dark"] {'), **_block(':root[data-theme="light"] {')},
}


@pytest.mark.parametrize("theme", THEMES)
def test_text_colours_reach_aa_on_every_background(theme):
    colours = THEMES[theme]
    low = [
        f"--{fg} on --{bg}: {_ratio(colours[fg], colours[bg]):.2f}"
        for fg in TEXT
        for bg in BACKGROUNDS
        if _ratio(colours[fg], colours[bg]) < 4.5
    ]
    assert not low, f"{theme}: " + "; ".join(low)
