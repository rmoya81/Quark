import base64

import pytest

from quark.agent import Agent
from quark.attachments import expand_with_images
from quark.commands import apply_model
from quark.message import Message
from quark.providers.base import CompletionResult, Provider
from quark.session import MemorySession
from quark.tools import default_registry
from quark.tools.base import ToolRegistry
from quark.tools.fs import ListDirTool, ReadFileTool
from quark.tools.search import SearchFilesTool

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


class Recording(Provider):
    name = "rec"

    def __init__(self, results=None):
        super().__init__("k", "m")
        self.results = list(results or [])
        self.calls = []

    def complete(self, messages, tools, system, on_delta=None):
        self.calls.append({"tools": [t.name for t in tools], "images": [len(m.images) for m in messages]})
        return self.results.pop(0) if self.results else CompletionResult(content="ok")


def test_read_file_continues_a_long_line_by_column(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.fs.MAX_READ_BYTES", 10)
    (tmp_path / "long.txt").write_text("abcdefghijklmnopqrstuvwxyz\nend\n")
    tool = ReadFileTool(tmp_path)
    first = tool.run("long.txt")
    assert first.startswith("abcdefghij") and "column=11" in first
    second = tool.run("long.txt", offset=1, column=11)
    assert second.startswith("klmnopqrst") and "column=21" in second
    last = tool.run("long.txt", offset=1, column=21)
    assert last.startswith("uvwxyz") and "offset=2" in last


def test_read_file_refuses_huge_files(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.fs.MAX_FILE_BYTES", 5)
    (tmp_path / "big.txt").write_text("0123456789")
    assert "larger than" in ReadFileTool(tmp_path).run("big.txt")


def test_list_dir_limit_and_symlinks(tmp_path):
    for i in range(5):
        (tmp_path / f"f{i}.txt").write_text("x")
    (tmp_path / "link").symlink_to(tmp_path / "f0.txt")
    out = ListDirTool(tmp_path).run(limit=2)
    assert out.count("\n") == 2 and "4 more" in out
    assert "l link" in ListDirTool(tmp_path).run()


def test_search_reports_columns_and_limit(tmp_path):
    (tmp_path / "a.txt").write_text("xx needle\nneedle\nneedle\n")
    out = SearchFilesTool(tmp_path).run(query="needle", mode="content", limit=2)
    assert "a.txt:1:4:" in out and "truncated at 2" in out


def test_search_stops_when_cancelled(tmp_path):
    import threading

    from quark.tools.cancel import current_cancel

    (tmp_path / "a.txt").write_text("needle\n")
    event = threading.Event()
    event.set()
    token = current_cancel.set(event)
    try:
        out = SearchFilesTool(tmp_path).run(query="needle")
    finally:
        current_cancel.reset(token)
    assert "stopped by the user" in out


def test_bare_image_paths_are_attached(tmp_path):
    (tmp_path / "shot.png").write_bytes(PNG)
    outside = tmp_path.parent / "outside_shot.png"
    outside.write_bytes(PNG)
    tools = default_registry(workspace=tmp_path)
    text, images = expand_with_images(f"what is in shot.png and '{outside}'?", tools)
    assert len(images) == 2
    # The model still can't read text files outside the workspace this way.
    secret = tmp_path.parent / "outside_secret.txt"
    secret.write_text("s3cret")
    text, images = expand_with_images(f"@{secret}", tools)
    assert "s3cret" not in text and images == []


def test_queued_mode_is_kept_per_message(tmp_path):
    provider = Recording()
    agent = Agent(provider, default_registry(workspace=tmp_path), MemorySession())
    agent.step("look around", mode="plan")
    assert "write_file" not in provider.calls[0]["tools"]
    assert agent.mode == "build" and agent.running_mode is None
    agent.step("now change it")
    assert "write_file" in provider.calls[1]["tools"]


def test_text_only_model_switch_is_refused_with_images(tmp_path):
    agent = Agent(Recording(), ToolRegistry(), MemorySession())
    agent.session.append(Message(role="user", content="x", images=[{"media_type": "image/png", "data": "QQ=="}]))
    models = [{"id": "text-only", "images": False}]
    with pytest.raises(ValueError, match="/new"):
        apply_model(agent, models, "text-only")
    assert agent.provider.model == "m"
    note = apply_model(agent, [{"id": "bare"}], "bare")
    assert "configured ones stay" in note


def test_no_images_flag_and_env(monkeypatch):
    from quark import cli, config

    monkeypatch.delenv("QUARK_IMAGES", raising=False)
    assert config.resolve_images() is True
    monkeypatch.setenv("QUARK_IMAGES", "0")
    assert config.resolve_images() is False
    assert cli.build_parser().parse_args(["--no-images", "chat"]).images is False


def test_evaluation_reports_provider_usage(tmp_path):
    from quark.evaluation import run_evaluation

    class Usage(Recording):
        def complete(self, messages, tools, system, on_delta=None):
            return CompletionResult(content="done", usage={"input": 10, "output": 2})

    from quark.evaluation import TASKS

    report = run_evaluation(Usage(), [next(iter(TASKS))])
    task = report["tasks"][0]
    assert task["reported_input_tokens"] >= 10 and task["reported_output_tokens"] >= 2


@pytest.mark.asyncio
async def test_tui_exit_and_slash_suggestions(tmp_path):
    from quark.tui import MentionSuggester, QuarkTUI

    suggester = MentionSuggester(tmp_path)
    assert await suggester.get_suggestion("/mo") == "/model"
    assert await suggester.get_suggestion("/model") is None

    app = QuarkTUI(agent=Agent(Recording(), ToolRegistry(), MemorySession()), provider_label="x/m")
    exits = []
    async with app.run_test() as pilot:
        app.exit = lambda *a, **k: exits.append(True)
        await pilot.press(*"/exit")
        await pilot.press("enter")
        await pilot.pause()
    assert exits == [True]


@pytest.mark.asyncio
async def test_tui_model_picker_switches(tmp_path):
    from quark.tui import ModelPicker, QuarkTUI

    provider = Recording()
    provider.list_models = lambda: [{"id": "m"}, {"id": "other", "context_window": 8000}]
    app = QuarkTUI(agent=Agent(provider, ToolRegistry(), MemorySession()), provider_label="x/m")
    async with app.run_test() as pilot:
        await pilot.press(*"/model")
        await pilot.press("enter")
        for _ in range(30):
            if isinstance(app.screen, ModelPicker):
                break
            await pilot.pause(0.05)
        assert isinstance(app.screen, ModelPicker)
        await pilot.press("down", "enter")
        await pilot.pause()
    assert provider.model == "other"
