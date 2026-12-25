"""The web UI's text colours stay readable: WCAG AA (4.5:1) against every background
they sit on, in the dark and the light theme (desktop/src/app.css)."""

import re
from pathlib import Path

import pytest

CSS_PATH = Path(__file__).resolve().parent.parent / "desktop" / "src" / "app.css"
CSS = CSS_PATH.read_text(encoding="utf-8")
TEXT = ("text", "text-2", "muted", "accent-fg", "warn")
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


def test_three_greys_and_one_type_scale():
    """One help grey (no fourth "faint" tone), no 11 px or 18 px steps, three weights."""
    assert not re.search(r"--faint:\s*#", CSS)
    assert "--fs-2xs" not in CSS and "--fs-xl:" not in CSS
    src = CSS_PATH.parent
    weights = set()
    for f in [*src.glob("components/*.svelte"), src / "app.css", src / "mobile.css"]:
        weights |= set(re.findall(r"font-weight:\s*(\d+)", f.read_text(encoding="utf-8")))
    assert weights <= {"400", "500", "600"}, weights


def test_sizes_come_from_the_scale():
    """No hand-picked pixel sizes: every font size is a --fs-* step (or relative, inside rendered markdown)."""
    src = CSS_PATH.parent
    loose = []
    for f in [*src.glob("*.svelte"), *src.glob("components/*.svelte"), src / "app.css", src / "mobile.css"]:
        for line in f.read_text(encoding="utf-8").splitlines():
            if re.search(r"font(-size)?:\s*[\d.]+px", line):
                loose.append(f"{f.name}: {line.strip()}")
    assert not loose, loose
