"""Renders real screenshots of `quark tui` (and an animated GIF from them) without
needing a live LLM provider: drives the actual QuarkTUI app with Textual's headless
pilot and a scripted fake provider, so what's captured is Quark's real interface —
the model's replies are canned, but the UI, the agent loop, the `run_shell` call (in
whatever shell Quark picks on this OS), the `spawn_agent` side agent and its merge
back, and the session tree are all real.

Run it on each OS to get that OS's demo: the shell output, paths and shell choice
(bash, Git Bash, zsh…) come from the machine it runs on, and the window frame drawn
around the screenshot matches that OS's default terminal (GNOME Terminal, Windows
Terminal, macOS Terminal). `.github/workflows/demo.yml` does exactly that on
ubuntu-latest, windows-latest and macos-latest.

Usage: python scripts/record_demo.py [output-dir] [--os linux|windows|macos]
       (default output dir: docs/assets; default --os: the one it runs on)
Writes <output-dir>/demo-<os>.gif and <output-dir>/screenshots/<os>/*.png.
Converting the SVG screenshots to PNG uses Playwright's Chromium (set
QUARK_DEMO_CHROMIUM to use an already-installed one), and the GIF uses Pillow:
`pip install playwright pillow`.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

from PIL import Image
from playwright.async_api import async_playwright
from rich.console import Console

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import quark.session
from quark.agent import Agent
from quark.message import Message, ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.tools import default_registry
from quark.tui import QuarkTUI

SIZE = (104, 34)
MODEL = "claude-sonnet-5-5"

Reply = CompletionResult | Callable[[list[Message]], CompletionResult]


class ScriptedProvider(Provider):
    """Returns canned replies in order, same shape a real one would (so usage/cost
    and tool-call handling in the Agent loop run for real, unchanged). A reply can
    be a function of the conversation so far, to quote a real tool result back."""

    name = "anthropic"

    def __init__(self, replies: list[Reply]):
        super().__init__(api_key="demo", model=MODEL)
        self._replies = list(replies)

    def complete(self, messages, tools, system, on_delta=None) -> CompletionResult:
        reply = self._replies.pop(0)
        result = reply(messages) if callable(reply) else reply
        if on_delta and result.content:
            on_delta(result.content)
        return result


def last_tool_output(messages: list[Message]) -> str:
    return next((m.content for m in reversed(messages) if m.role == "tool"), "")


def shell_name(tools) -> str:
    shell = tools.get("run_shell")
    windows_shell = getattr(shell, "windows_shell", None)
    if windows_shell is not None:
        return windows_shell.name
    return "/bin/sh"  # run_shell's POSIX default (shell=True)


def git(workspace: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.com", "-c", "commit.gpgsign=false", *args],
        cwd=workspace,
        check=True,
        capture_output=True,
    )


def make_workspace(root: Path) -> Path:
    workspace = root / "demo-project"
    (workspace / "src").mkdir(parents=True)
    (workspace / "README.md").write_text("# demo-project\n\nA tiny CLI that greets people.\n", newline="")
    (workspace / "src" / "greet.py").write_text(
        'def greet(name: str) -> str:\n    return f"Hello, {name}!"\n', newline=""
    )
    git(workspace, "init", "-q", "-b", "main")
    git(workspace, "add", "-A")
    git(workspace, "commit", "-q", "-m", "Initial commit")
    return workspace


def build_app(workspace: Path) -> QuarkTUI:

    def shell_answer(messages: list[Message]) -> CompletionResult:
        output = last_tool_output(messages).replace("[exit code 0]", "").strip()
        return CompletionResult(
            content=f"Ran it in **{shell}**, everything's committed:\n\n```text\n{output}\n```",
            usage={"input": 940, "output": 41},
        )

    def merged_answer(messages: list[Message]) -> CompletionResult:
        merged = re.search(r"Changed: (.+)\]", last_tool_output(messages))
        files = merged.group(1) if merged else "nothing"
        return CompletionResult(
            content=(
                f"The side agent wrote the tests in its own isolated copy, and its changes were "
                f"merged back automatically: `{files}`."
            ),
            usage={"input": 1310, "output": 36},
        )

    test_file = (
        "from src.greet import greet\n\n\n"
        "def test_greet():\n"
        '    assert greet("Ada") == "Hello, Ada!"\n'
    )
    replies: list[Reply] = [
        CompletionResult(
            content="`demo-project` is a tiny CLI with one function, `greet()` in `src/greet.py`, and no tests yet.",
            usage={"input": 610, "output": 29},
        ),
        CompletionResult(
            content="",
            tool_calls=[ToolCall(id="call_1", name="run_shell", arguments={"command": "uname -s && git status -sb"})],
            stop_reason="tool_calls",
            usage={"input": 760, "output": 24},
        ),
        shell_answer,
        CompletionResult(
            content="",
            tool_calls=[
                ToolCall(
                    id="call_2",
                    name="spawn_agent",
                    arguments={"task": "Write pytest tests for src/greet.py in tests/test_greet.py"},
                )
            ],
            stop_reason="tool_calls",
            usage={"input": 1050, "output": 31},
        ),
        # The side agent's own turns (same provider, its own isolated worktree):
        CompletionResult(
            content="",
            tool_calls=[
                ToolCall(
                    id="side_1",
                    name="write_file",
                    arguments={"path": "tests/test_greet.py", "content": test_file},
                )
            ],
            stop_reason="tool_calls",
            usage={"input": 480, "output": 52},
        ),
        CompletionResult(content="Added tests/test_greet.py.", usage={"input": 560, "output": 9}),
        merged_answer,
    ]
    provider = ScriptedProvider(replies)
    session = Session("main", workspace=workspace)
    tools = default_registry(
        workspace=workspace,
        allow_shell=True,
        shell_auto=True,
        shell_sandbox=False,
        subagents_mode="auto",
        provider=provider,
    )
    global shell
    shell = shell_name(tools)
    agent = Agent(provider=provider, tools=tools, session=session)
    return QuarkTUI(agent=agent, provider_label=f"anthropic/{MODEL}")


shell = "sh"


# --- window chrome ---------------------------------------------------------------
# Textual's own SVG export draws a generic frame; these redraw it the way each OS's
# default terminal looks, around the same (real) screen content.

CHROME_MARKER = "<!--quark-chrome-->"


def chrome_linux(width: int, height: int, title: str) -> str:
    # GNOME Terminal / Ptyxis (Adwaita dark header bar).
    return f"""
<rect x="0" y="0" width="{width}" height="{height}" rx="12" fill="#1e1e1e" stroke="#3a3a3a"/>
<path d="M0 12 a12 12 0 0 1 12 -12 h{width - 24} a12 12 0 0 1 12 12 v34 h-{width} z" fill="#303030"/>
<text x="{width / 2}" y="29" fill="#ffffff" font-family="Cantarell, Ubuntu, 'DejaVu Sans', sans-serif"
      font-size="14" font-weight="bold" text-anchor="middle">{title}</text>
<circle cx="{width - 22}" cy="23" r="11" fill="#454545"/>
<path d="M{width - 26} 19 l8 8 M{width - 18} 19 l-8 8" stroke="#fff" stroke-width="1.6"/>
"""


def chrome_windows(width: int, height: int, title: str) -> str:
    # Windows Terminal (Windows 11, dark): tab strip with the profile's tab, new-tab
    # and dropdown buttons, then minimize/maximize/close on the right.
    return f"""
<rect x="0" y="0" width="{width}" height="{height}" rx="8" fill="#0c0c0c" stroke="#444"/>
<path d="M0 8 a8 8 0 0 1 8 -8 h{width - 16} a8 8 0 0 1 8 8 v32 h-{width} z" fill="#202020"/>
<path d="M8 40 v-28 a6 6 0 0 1 6 -6 h208 a6 6 0 0 1 6 6 v28 z" fill="#0c0c0c"/>
<rect x="20" y="16" width="16" height="14" rx="2" fill="#2671be"/>
<path d="M24 19 l4 4 l-4 4" stroke="#fff" stroke-width="1.5" fill="none"/>
<text x="44" y="28" fill="#ffffff" font-family="'Segoe UI', 'Segoe UI Variable', sans-serif" font-size="13">{title}</text>
<path d="M205 18 l8 8 M213 18 l-8 8" stroke="#ccc" stroke-width="1.2"/>
<path d="M246 23 h12 M252 17 v12" stroke="#ccc" stroke-width="1.2"/>
<path d="M276 20 l5 5 l5 -5" stroke="#ccc" stroke-width="1.2" fill="none"/>
<path d="M{width - 128} 21 h10" stroke="#fff" stroke-width="1"/>
<rect x="{width - 81}" y="16" width="10" height="10" fill="none" stroke="#fff" stroke-width="1"/>
<path d="M{width - 32} 16 l10 10 M{width - 22} 16 l-10 10" stroke="#fff" stroke-width="1"/>
"""


def chrome_macos(width: int, height: int, title: str) -> str:
    # macOS Terminal.app (dark appearance): traffic lights and a centered title.
    return f"""
<rect x="0" y="0" width="{width}" height="{height}" rx="11" fill="#1e1e1e" stroke="#555"/>
<path d="M0 11 a11 11 0 0 1 11 -11 h{width - 22} a11 11 0 0 1 11 11 v21 h-{width} z" fill="#383838"/>
<circle cx="20" cy="16" r="6" fill="#ff5f57"/>
<circle cx="40" cy="16" r="6" fill="#febc2e"/>
<circle cx="60" cy="16" r="6" fill="#28c840"/>
<text x="{width / 2}" y="21" fill="#d9d9d9" font-family="-apple-system, 'SF Pro Text', 'Helvetica Neue', sans-serif"
      font-size="13" font-weight="600" text-anchor="middle">{title}</text>
"""


CHROMES = {
    "linux": (chrome_linux, 46),
    "windows": (chrome_windows, 40),
    "macos": (chrome_macos, 32),
}


def window_title(os_name: str, workspace: Path) -> str:
    cols, rows = SIZE
    if os_name == "windows":
        return "PowerShell"
    if os_name == "macos":
        return f"demo-project — quark tui — {cols}×{rows}"
    return "~/demo-project: quark tui"


def screenshot_svg(app: QuarkTUI, os_name: str, title: str) -> str:
    """Same as App.export_screenshot(), but with this OS's terminal window frame."""
    width, height = app.size
    console = Console(
        width=width,
        height=height,
        file=io.StringIO(),
        force_terminal=True,
        color_system="truecolor",
        record=True,
        legacy_windows=False,
        safe_box=False,
    )
    console.print(app.screen._compositor.render_update(full=True, screen_stack=app._background_screens))
    svg = console.export_svg(title="")
    # Rich's own frame (a rounded rect, a title and three dots) sits between </defs>
    # and the content group, which is the <g> clipped to the terminal area.
    chrome_fn, bar = CHROMES[os_name]
    head, _, rest = svg.partition("</defs>")
    content = re.search(r'<g transform="translate\(([\d.]+), ([\d.]+)\)" clip-path=.*', rest, re.S)
    view_box = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', head)
    width, height = float(view_box.group(1)), float(view_box.group(2))
    # Rich leaves 40px on top for its title bar; ours is `bar` tall, plus a little air.
    top = bar + 4
    height += top - float(content.group(2))
    head = head.replace(view_box.group(0), f'viewBox="0 0 {width:g} {height:g}"')
    body = content.group(0).replace(f"{content.group(1)}, {content.group(2)})", f"{content.group(1)}, {top})", 1)
    return f"{head}</defs>\n{chrome_fn(int(width), int(height), title)}\n{body}"


# --- recording -------------------------------------------------------------------


async def record(os_name: str) -> list[tuple[str, int]]:
    """Returns (svg, hold in ms) per frame."""
    frames: list[tuple[str, int]] = []
    root = Path(tempfile.mkdtemp(prefix="quark-demo-"))
    try:
        workspace = make_workspace(root)
        # Keep the demo's sessions (and its /tree) out of the real ~/.quark.
        quark.session.SESSIONS_DIR = root / "sessions"
        app = build_app(workspace)
        title = window_title(os_name, workspace)

        async with app.run_test(size=SIZE) as pilot:

            async def snap(hold: int) -> None:
                await pilot.pause(0.05)
                frames.append((screenshot_svg(app, os_name, title), hold))

            async def settle() -> None:
                for _ in range(100):
                    await pilot.pause(0.1)
                    if not app.workers._workers or all(w.is_finished for w in app.workers):
                        break
                await pilot.pause(0.3)

            async def type_and_send(text: str, hold: int = 2600, chunk: int = 6) -> None:
                for i in range(0, len(text), chunk):
                    await pilot.press(*text[i : i + chunk])
                    await snap(90)
                await snap(400)
                await pilot.press("enter")
                await settle()
                app.query_one("#log").scroll_end(animate=False)
                await snap(hold)

            await pilot.pause()
            await snap(1600)
            await type_and_send("What is this project?", hold=2200)
            await type_and_send("Check the repo status with run_shell", hold=3200)
            await type_and_send("Write tests for greet() with a side agent", hold=3400)
            await type_and_send("/fork try-click", hold=1600)
            await type_and_send("/tree", hold=3400)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return frames


async def svg_to_png(svgs: list[str], scratch: Path) -> list[Path]:
    pngs: list[Path] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=os.environ.get("QUARK_DEMO_CHROMIUM") or None)
        page = await browser.new_page(viewport={"width": 1400, "height": 1000}, device_scale_factor=1)
        for i, svg in enumerate(svgs):
            svg_path = scratch / f"{i:03}.svg"
            svg_path.write_text(svg, encoding="utf-8")
            await page.goto(svg_path.as_uri())
            await page.wait_for_load_state("networkidle")
            png_path = scratch / f"{i:03}.png"
            await page.locator("svg").screenshot(path=str(png_path), omit_background=True)
            pngs.append(png_path)
        await browser.close()
    return pngs


def build_gif(pngs: list[Path], holds: list[int], out_path: Path, max_width: int = 1000) -> None:
    images = []
    for path in pngs:
        rgba = Image.open(path).convert("RGBA")
        # Flatten the transparent rounded corners onto white (GitHub/docs light page).
        flat = Image.new("RGB", rgba.size, (255, 255, 255))
        flat.paste(rgba, mask=rgba.split()[3])
        if flat.width > max_width:
            ratio = max_width / flat.width
            flat = flat.resize((max_width, round(flat.height * ratio)), Image.LANCZOS)
        images.append(flat)
    # One shared palette keeps the GIF small and stops colors flickering between frames.
    palette = images[-1].quantize(colors=255, method=Image.Quantize.MEDIANCUT)
    frames = [img.quantize(palette=palette, dither=Image.Dither.NONE) for img in images]
    frames[0].save(out_path, save_all=True, append_images=frames[1:], duration=holds, loop=0, optimize=True)


def current_os() -> str:
    return {"Windows": "windows", "Darwin": "macos"}.get(platform.system(), "linux")


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("out_dir", nargs="?", default="docs/assets", type=Path)
    parser.add_argument("--os", choices=sorted(CHROMES), default=current_os(), dest="os_name")
    args = parser.parse_args()

    frames = await record(args.os_name)
    scratch = Path(tempfile.mkdtemp(prefix="quark-demo-png-"))
    try:
        pngs = await svg_to_png([svg for svg, _ in frames], scratch)
        shots = args.out_dir / "screenshots" / args.os_name
        shots.mkdir(parents=True, exist_ok=True)
        # Still screenshots: the frame held longest after each step.
        keep = [i for i, (_, hold) in enumerate(frames) if hold >= 1600]
        for n, i in enumerate(keep, 1):
            shutil.copy(pngs[i], shots / f"{n:02}.png")
        gif = args.out_dir / f"demo-{args.os_name}.gif"
        build_gif(pngs, [hold for _, hold in frames], gif)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    print(f"Wrote {gif} ({gif.stat().st_size // 1024} KB, {len(frames)} frames) and {len(keep)} screenshots to {shots}")


if __name__ == "__main__":
    asyncio.run(main())
