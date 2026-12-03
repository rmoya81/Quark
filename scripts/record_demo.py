"""Renders real screenshots of `quark tui` (and a GIF from them) without needing a
live LLM provider: drives the actual QuarkTUI app with Textual's headless pilot and
a scripted fake provider, so what's captured is Quark's real interface — the model's
replies are canned, but the UI, the agent loop, and the `run_shell` call are real.

Usage: python scripts/record_demo.py [output-dir]   (default: docs/assets)
Needs the `docs` extra isn't required; Textual (a core dependency) is enough.
Converting the SVG screenshots to PNG and assembling the GIF uses Playwright's
bundled Chromium and Pillow — see install.sh / `pip install -e ".[dev]"`.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

from playwright.async_api import async_playwright
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from quark.agent import Agent
from quark.providers.base import CompletionResult, Provider
from quark.message import ToolCall
from quark.session import Session
from quark.tools import default_registry
from quark.tui import QuarkTUI


class ScriptedProvider(Provider):
    """Returns canned replies in order, same shape a real one would (so usage/cost
    and tool-call handling in the Agent loop run for real, unchanged)."""

    name = "anthropic"

    def __init__(self, responses: list[CompletionResult]):
        super().__init__(api_key="demo", model="claude-sonnet-5.5")
        self._responses = list(responses)

    def complete(self, messages, tools, system, on_delta=None) -> CompletionResult:
        result = self._responses.pop(0)
        if on_delta and result.content:
            on_delta(result.content)
        return result


def build_app(workspace: Path) -> QuarkTUI:
    (workspace / "README.md").write_text(
        "# demo-project\n\nA small example project used only to record Quark's own demo.\n"
    )
    responses = [
        CompletionResult(
            content=(
                "This is `demo-project`: a small example repo with just a README, used to "
                "show Quark's terminal UI."
            ),
            usage={"input": 420, "output": 38},
        ),
        CompletionResult(
            content="",
            tool_calls=[ToolCall(id="call_1", name="run_shell", arguments={"command": "ls -la"})],
            stop_reason="tool_calls",
            usage={"input": 610, "output": 22},
        ),
        CompletionResult(
            content="Just `README.md` in here for now.",
            usage={"input": 700, "output": 14},
        ),
    ]
    provider = ScriptedProvider(responses)
    session = Session("demo", workspace=workspace)
    tools = default_registry(workspace=workspace, allow_shell=True, shell_auto=True, shell_sandbox=False)
    agent = Agent(provider=provider, tools=tools, session=session)
    return QuarkTUI(agent=agent, provider_label="anthropic/claude-sonnet-5.5")


async def record(out_dir: Path) -> list[Path]:
    svg_dir = Path(tempfile.mkdtemp(prefix="quark-demo-svg-"))
    frames: list[Path] = []
    with tempfile.TemporaryDirectory() as workspace_dir:
        workspace = Path(workspace_dir)
        app = build_app(workspace)

        async def snap(name: str) -> None:
            path = app.save_screenshot(filename=f"{name}.svg", path=str(svg_dir))
            frames.append(Path(path))

        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            await snap("01-welcome")

            await pilot.press(*"What is this project?")
            await pilot.press("enter")
            await pilot.pause(0.3)
            await snap("02-question")

            await pilot.press(*"List the files in this repo with run_shell")
            await pilot.press("enter")
            await pilot.pause(0.3)
            await snap("03-run-shell")

            await pilot.press(*"/fork exploracion")
            await pilot.press("enter")
            await pilot.pause(0.2)
            await snap("04-fork")

    out_dir.mkdir(parents=True, exist_ok=True)
    png_paths = await svg_to_png(frames, out_dir)
    shutil.rmtree(svg_dir, ignore_errors=True)
    return png_paths


async def svg_to_png(svg_paths: list[Path], out_dir: Path) -> list[Path]:
    png_paths: list[Path] = []
    async with async_playwright() as pw:
        # Set QUARK_DEMO_CHROMIUM if Playwright's own browser isn't installed here
        # (e.g. a pre-provisioned sandbox with its own Chromium at a fixed path)
        # instead of running `playwright install`.
        browser = await pw.chromium.launch(executable_path=os.environ.get("QUARK_DEMO_CHROMIUM") or None)
        page = await browser.new_page(viewport={"width": 1280, "height": 720}, device_scale_factor=1)
        for svg_path in svg_paths:
            await page.goto(svg_path.as_uri())
            png_path = out_dir / f"{svg_path.stem}.png"
            await page.screenshot(path=str(png_path))
            png_paths.append(png_path)
        await browser.close()
    return png_paths


def build_gif(png_paths: list[Path], out_path: Path, hold_ms: int = 2200, max_width: int = 1000) -> None:
    images = [Image.open(p).convert("RGB") for p in png_paths]
    if images[0].width > max_width:
        ratio = max_width / images[0].width
        images = [img.resize((max_width, round(img.height * ratio)), Image.LANCZOS) for img in images]
    images[0].save(
        out_path,
        save_all=True,
        append_images=images[1:],
        duration=hold_ms,
        loop=0,
        optimize=True,
    )


async def main() -> None:
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("docs/assets")
    png_paths = await record(out_dir)
    build_gif(png_paths, out_dir / "demo.gif")
    print(f"Wrote {len(png_paths)} screenshots and {out_dir / 'demo.gif'} to {out_dir}")


if __name__ == "__main__":
    asyncio.run(main())
