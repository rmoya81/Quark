import asyncio
import sys

import pytest

from quark.agent import Agent
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.tools.base import ToolRegistry


class FakeProvider(Provider):
    name = "fake"

    def __init__(self, responses: list[CompletionResult]):
        super().__init__(api_key="fake", model="fake-model")
        self._responses = list(responses)

    def complete(self, messages, tools, system, on_delta=None) -> CompletionResult:
        result = self._responses.pop(0)
        if on_delta and result.content:
            on_delta(result.content)
        return result


def make_session(tmp_path, monkeypatch, name="tui-test") -> Session:
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    return Session(name)


def make_app(tmp_path, monkeypatch, responses=None):
    from quark.tui import QuarkTUI

    session = make_session(tmp_path, monkeypatch)
    provider = FakeProvider(responses if responses is not None else [CompletionResult(content="hello from quark")])
    agent = Agent(provider=provider, tools=ToolRegistry(), session=session)
    return QuarkTUI(agent=agent, provider_label="fake/fake-model")


# The agent step itself runs in a background worker thread (so real streaming
# doesn't freeze the UI), which makes asserting on its *result* from a headless
# test timing-dependent and a source of CI flakiness. We keep this test to a
# deterministic smoke check instead: the app mounts, the chrome renders, and
# typing + submitting a message doesn't crash and produces the user bubble.
# Agent.step() itself already has thorough, non-flaky coverage in
# tests/test_agent.py and tests/test_compact.py.
async def test_tui_mounts_and_shows_user_message(tmp_path, monkeypatch):
    from textual.widgets import Footer, Header
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch)

    async with app.run_test() as pilot:
        assert app.query_one(Header)
        assert app.query_one(Footer)
        prompt = app.query_one("#prompt", Input)
        assert prompt.has_focus

        await pilot.press(*"hola")
        await pilot.press("enter")
        await pilot.pause()

        assert prompt.value == ""
        user_bubbles = app.query(".bubble.user")
        assert len(user_bubbles) == 1
        user_content = app.query_one(".bubble.user .content")
        assert "hola" in str(user_content.render())


async def test_tui_model_command_shows_current_model_with_no_argument(tmp_path, monkeypatch):
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch)

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"/model")
        await pilot.press("enter")
        await pilot.pause()

        assert prompt.value == ""
        assert len(app.query(".bubble.user")) == 0
        system_content = app.query_one(".bubble.system .content")
        assert "fake-model" in system_content.source


async def test_tui_model_command_changes_model(tmp_path, monkeypatch):
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch)

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"/model gpt-5")
        await pilot.press("enter")
        await pilot.pause()

        assert prompt.value == ""
        assert app.agent.provider.model == "gpt-5"
        assert app.provider_label == "fake/gpt-5"
        assert app.sub_title.startswith("Build · GPT 5 (Fake) · ~")
        system_content = app.query_one(".bubble.system .content")
        assert "gpt-5" in system_content.source


async def test_tui_new_command_starts_a_new_session_and_keeps_the_old_one(tmp_path, monkeypatch):
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch)

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"hola")
        await pilot.press("enter")
        await pilot.pause()
        assert len(app.query(".bubble.user")) == 1
        assert await _wait_for(pilot, lambda: not app._busy)
        assert len(app.agent.session.messages) > 0
        old = app.agent.session

        await pilot.press(*"/new")
        await pilot.press("enter")
        await pilot.pause()

        assert app.agent.session.messages == []
        assert app.agent.session.name != old.name and app.agent.session.name.startswith("chat-")
        assert old.path.is_file()  # the previous conversation is kept
        assert len(app.query(".bubble.user")) == 0
        assert len(app.query(".bubble.system")) == 1


async def test_tui_fork_command_switches_to_a_new_session(tmp_path, monkeypatch):
    from quark.session import Session
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch)

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"hola")
        await pilot.press("enter")
        assert await _wait_for(pilot, lambda: not app._busy)
        assert len(app.agent.session.messages) == 2

        await pilot.press(*"/fork branch")
        await pilot.press("enter")
        await pilot.pause()

        assert app.agent.session.name == "branch"
        assert len(app.agent.session.messages) == 2
        assert len(app.query(".bubble.user")) == 1  # remounted from the forked history
        original = Session("tui-test")
        assert len(original.messages) == 2  # untouched


async def test_tui_fork_command_can_go_back_n_messages(tmp_path, monkeypatch):
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch)

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"hola")
        await pilot.press("enter")
        assert await _wait_for(pilot, lambda: not app._busy)
        assert len(app.agent.session.messages) == 2

        await pilot.press(*"/fork branch 2")
        await pilot.press("enter")
        await pilot.pause()

        assert app.agent.session.name == "branch"
        assert app.agent.session.messages == []
        assert len(app.query(".bubble.user")) == 0


async def test_tui_fork_command_without_a_name_shows_usage(tmp_path, monkeypatch):
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch)

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"/fork")
        await pilot.press("enter")
        await pilot.pause()

        assert app.agent.session.name == "tui-test"
        system_content = app.query_one(".bubble.system .content")
        assert "Usage: /fork" in system_content.source


async def test_tui_clone_command_switches_to_a_new_session_with_all_messages(tmp_path, monkeypatch):
    from quark.session import Session
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch)

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"hola")
        await pilot.press("enter")
        assert await _wait_for(pilot, lambda: not app._busy)
        assert len(app.agent.session.messages) == 2

        await pilot.press(*"/clone copy")
        await pilot.press("enter")
        await pilot.pause()

        assert app.agent.session.name == "copy"
        assert len(app.agent.session.messages) == 2
        assert app.agent.session.parent == {"name": "tui-test", "relation": "clone", "at": 2}
        original = Session("tui-test")
        assert len(original.messages) == 2  # untouched


async def test_tui_clone_command_without_a_name_shows_usage(tmp_path, monkeypatch):
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch)

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"/clone")
        await pilot.press("enter")
        await pilot.pause()

        assert app.agent.session.name == "tui-test"
        system_content = app.query_one(".bubble.system .content")
        assert "Usage: /clone" in system_content.source


async def test_tui_rewind_command_archives_and_summarizes(tmp_path, monkeypatch):
    from quark.session import Session
    from quark.tui import PromptArea as Input

    app = make_app(
        tmp_path,
        monkeypatch,
        responses=[CompletionResult(content="hello from quark"), CompletionResult(content="was trying X")],
    )

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"hola")
        await pilot.press("enter")
        assert await _wait_for(pilot, lambda: not app._busy)
        assert len(app.agent.session.messages) == 2

        await pilot.press(*"/rewind 2")
        await pilot.press("enter")
        await pilot.pause(0.2)

        assert app.agent.session.messages == []
        abandoned = Session("tui-test-abandoned")
        assert len(abandoned.messages) == 2
        assert abandoned.parent["summary"] == "was trying X"
        system_contents = app.query(".bubble.system .content")
        assert "was trying X" in system_contents[-1].source


async def test_tui_rewind_command_without_a_number_shows_usage(tmp_path, monkeypatch):
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch)

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"/rewind")
        await pilot.press("enter")
        await pilot.pause(0.1)

        system_content = app.query_one(".bubble.system .content")
        assert "Usage: /rewind" in system_content.source


async def test_tui_tree_command_shows_fork_and_clone_lineage(tmp_path, monkeypatch):
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch)

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"hola")
        await pilot.press("enter")
        assert await _wait_for(pilot, lambda: not app._busy)

        await pilot.press(*"/fork branch")
        await pilot.press("enter")
        await pilot.pause()

        await pilot.press(*"/tree")
        await pilot.press("enter")
        await pilot.pause()

        system_contents = app.query(".bubble.system .content")
        tree_text = system_contents[-1].source
        assert "tui-test" in tree_text
        assert "branch" in tree_text
        assert "current" in tree_text


async def test_tui_compact_command_summarizes_session(tmp_path, monkeypatch):
    from quark.tui import PromptArea as Input

    app = make_app(
        tmp_path,
        monkeypatch,
        responses=[CompletionResult(content="hello from quark"), CompletionResult(content="summary of it all")],
    )

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"hola")
        await pilot.press("enter")
        assert await _wait_for(pilot, lambda: not app._busy)
        assert len(app.agent.session.messages) == 2  # user turn + assistant reply

        await pilot.press(*"/compact")
        await pilot.press("enter")
        await pilot.pause(0.1)

        assert len(app.agent.session.messages) == 1
        assert "summary of it all" in app.agent.session.messages[0].content
        system_bubbles = app.query(".bubble.system")
        assert len(system_bubbles) == 1
        system_content = app.query_one(".bubble.system .content")
        assert "Compacted conversation: history ~" in system_content.source
        assert "total context ~" in system_content.source


async def test_tui_compact_command_with_empty_session_is_a_noop(tmp_path, monkeypatch):
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch, responses=[])

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"/compact")
        await pilot.press("enter")
        await pilot.pause(0.1)

        assert app.agent.session.messages == []
        system_content = app.query_one(".bubble.system .content")
        assert "Nothing to compact" in system_content.source


async def test_tui_status_bar_shows_percent_and_cost(tmp_path, monkeypatch):
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch, responses=[CompletionResult(content="hi", usage={"input": 100, "output": 50})])

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"hola")
        await pilot.press("enter")
        assert await _wait_for(pilot, lambda: not app._busy)

        assert "tokens" in app.sub_title
        assert "$" not in app.sub_title  # fake-model has no known price


async def test_tui_unknown_command_shows_help(tmp_path, monkeypatch):
    from quark.tui import PromptArea as Input

    app = make_app(tmp_path, monkeypatch)

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", Input)
        await pilot.press(*"/bogus")
        await pilot.press("enter")
        await pilot.pause()

        assert prompt.value == ""
        system_content = app.query_one(".bubble.system .content")
        assert "Unknown command" in system_content.source


def test_tui_import_error_without_textual_gives_friendly_message(monkeypatch):
    import argparse

    from quark import cli

    # The documented way to simulate a missing module: sys.modules[name] = None
    # makes the import machinery raise ImportError regardless of any real
    # module already cached there from other tests in this file.
    monkeypatch.setitem(sys.modules, "quark.tui", None)

    with pytest.raises(RuntimeError, match=r"pip install textual"):
        cli.run_tui(argparse.Namespace())


@pytest.mark.asyncio
async def test_tui_asks_before_running_shell_commands(tmp_path, monkeypatch):
    from quark.tools import default_registry
    from quark.tui import QuarkTUI, ApprovalScreen

    session = make_session(tmp_path, monkeypatch)
    agent = Agent(
        provider=FakeProvider([]),
        tools=default_registry(workspace=tmp_path, allow_shell=True),
        session=session,
    )
    app = QuarkTUI(agent=agent, provider_label="fake/fake-model")
    shell = agent.tools.get("run_shell")
    results = []

    async with app.run_test() as pilot:
        import threading

        worker = threading.Thread(target=lambda: results.append(shell.run(command="touch made.txt")))
        worker.start()
        for _ in range(50):
            await pilot.pause(0.05)
            if isinstance(app.screen, ApprovalScreen):
                break
        assert isinstance(app.screen, ApprovalScreen)
        await pilot.press("n")
        for _ in range(50):
            await pilot.pause(0.05)
            if results:
                break
        worker.join(timeout=5)

    assert results[0].startswith("Error: command rejected")
    assert not (tmp_path / "made.txt").exists()


def test_tui_routes_approvals_of_tools_unlocked_later(tmp_path, monkeypatch):
    from quark.tools import default_registry
    from quark.tui import QuarkTUI

    tools = default_registry(workspace=tmp_path, allow_shell=True, progressive=True)
    agent = Agent(provider=FakeProvider([]), tools=tools, session=make_session(tmp_path, monkeypatch))
    app = QuarkTUI(agent=agent, provider_label="fake/fake-model")
    tools.get("request_tools").run("shell")
    assert tools.get("run_shell").confirm.func == app._confirm


@pytest.mark.asyncio
async def test_tui_tab_toggles_plan_mode(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt")
        await pilot.press(*"draft")
        await pilot.press("tab")
        await pilot.pause()

        assert app.agent.mode == "plan"
        assert app.sub_title.startswith("Plan")
        assert prompt.placeholder.startswith("Plan")
        assert prompt.value == "draft"

        await pilot.press("tab")
        await pilot.pause()
        assert app.agent.mode == "momentum"
        assert app.sub_title.startswith("Momentum")
        assert prompt.placeholder.startswith("» Momentum")

        await pilot.press("tab")
        await pilot.pause()
        assert app.agent.mode == "build"


@pytest.mark.asyncio
async def test_tui_plan_and_build_commands(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    async with app.run_test() as pilot:
        await pilot.press(*"/plan")
        await pilot.press("enter")
        await pilot.pause()
        assert app.agent.mode == "plan"

        await pilot.press(*"/build")
        await pilot.press("enter")
        await pilot.pause()
        assert app.agent.mode == "build"


async def _wait_for(pilot, condition, seconds=20.0):
    # Up to `seconds` by the clock. It was 60 pauses of 0.05 s (3 s): on a slow runner (Windows,
    # Python 3.10) a turn that writes a file and takes its checkpoint sometimes needed more, and
    # test_tui_undo_restores_files failed at random. The condition is the same; only the wait grew.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while loop.time() < deadline:
        await pilot.pause(0.05)
        if condition():
            return True
    return condition()


@pytest.mark.asyncio
async def test_tui_shows_tool_calls_in_the_reply(tmp_path, monkeypatch):
    from quark.message import ToolCall
    from quark.tools import default_registry
    from quark.tui import QuarkTUI

    (tmp_path / "a.txt").write_text("hello")
    responses = [
        CompletionResult(content="", tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "a.txt"})]),
        CompletionResult(content="it says hello"),
    ]
    agent = Agent(
        provider=FakeProvider(responses),
        tools=default_registry(workspace=tmp_path),
        session=make_session(tmp_path, monkeypatch),
    )
    app = QuarkTUI(agent=agent, provider_label="fake/fake-model")

    async with app.run_test() as pilot:
        await pilot.press(*"what's in it")
        await pilot.press("enter")
        assert await _wait_for(pilot, lambda: not app._busy)

        tool_line = str(app.query_one(".bubble.assistant .tool").render())
        assert "Read a file: a.txt" in tool_line  # as the page says it, not read_file(path=…)
        assert "✓" in tool_line


@pytest.mark.asyncio
async def test_tui_escape_stops_a_reply(tmp_path, monkeypatch):
    import threading

    from quark.tui import QuarkTUI

    started = threading.Event()

    class SlowProvider(FakeProvider):
        def complete(self, messages, tools, system, on_delta=None):
            on_delta("partial")
            started.set()
            for _ in range(100):
                threading.Event().wait(0.02)
                on_delta(".")
            return CompletionResult(content="never")

    agent = Agent(provider=SlowProvider([]), tools=ToolRegistry(), session=make_session(tmp_path, monkeypatch))
    app = QuarkTUI(agent=agent, provider_label="fake/fake-model")

    async with app.run_test() as pilot:
        await pilot.press(*"go")
        await pilot.press("enter")
        assert await _wait_for(pilot, started.is_set)
        await pilot.press("escape")
        assert await _wait_for(pilot, lambda: not app._busy)

    assert agent.session.messages[-1].content.endswith("[stopped by the user]")


@pytest.mark.asyncio
async def test_tui_init_is_blocked_in_plan_mode(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    async with app.run_test() as pilot:
        await pilot.press("tab")
        await pilot.press(*"/init")
        await pilot.press("enter")
        await pilot.pause()

        assert "not available in Plan mode" in app.query_one(".bubble.system .content").source


@pytest.mark.asyncio
async def test_mention_suggester_completes_paths(tmp_path):
    from quark.tui import MentionSuggester

    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("")
    suggester = MentionSuggester(tmp_path)

    assert await suggester.get_suggestion("see @gui") == "see @docs/guide.md"
    assert await suggester.get_suggestion("see gui") is None


@pytest.mark.asyncio
async def test_tui_read_dir_command(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    docs.mkdir()
    app = make_app(tmp_path, monkeypatch)
    async with app.run_test() as pilot:
        await pilot.press(*f"/read-dir add {docs}")
        await pilot.press("enter")
        await pilot.pause()

        assert list(app.agent.tools.read_roots) == [docs.resolve()]
        assert "can now read" in app.query_one(".bubble.system .content").source


async def test_tui_keeps_text_streamed_before_a_tool_call(tmp_path, monkeypatch):
    from textual.widgets import Markdown

    from quark.message import ToolCall
    from quark.tui import PromptArea

    responses = [
        CompletionResult(content="Voy a mirar el archivo.", tool_calls=[ToolCall(id="1", name="nope", arguments={})]),
        CompletionResult(content="Respuesta final."),
    ]
    app = make_app(tmp_path, monkeypatch, responses)

    async with app.run_test() as pilot:
        app.query_one("#prompt", PromptArea).focus()
        await pilot.press(*"hola", "enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

        texts = [w.source for w in app.query(".bubble.assistant Markdown").results(Markdown)]
        assert texts == ["Voy a mirar el archivo.", "Respuesta final."]


async def test_tui_mention_dropdown_lists_and_navigates_matches(tmp_path, monkeypatch):
    from textual.widgets import OptionList

    from quark.tools import default_registry
    from quark.tui import PromptArea, QuarkTUI

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "parser.py").write_text("")
    (tmp_path / "src" / "printer.py").write_text("")

    session = make_session(tmp_path, monkeypatch)
    agent = Agent(provider=FakeProvider([]), tools=default_registry(workspace=tmp_path), session=session)
    app = QuarkTUI(agent=agent, provider_label="fake/fake-model")

    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", PromptArea)
        mentions = app.query_one("#mentions", OptionList)
        assert mentions.display is False

        await pilot.press(*"@p")
        await pilot.pause()
        assert mentions.display is True
        assert mentions.option_count == 2
        assert prompt.mention_active is True
        first_highlight = mentions.highlighted

        await pilot.press("down")
        await pilot.pause()
        assert mentions.highlighted != first_highlight

        await pilot.press("enter")
        await pilot.pause()
        assert mentions.display is False
        assert prompt.mention_active is False
        assert prompt.text in ("@src/parser.py", "@src/printer.py")


@pytest.mark.asyncio
async def test_tui_custom_command_expands_and_sends_prompt(tmp_path, monkeypatch):
    from quark.tui import QuarkTUI
    from quark.user_commands import UserCommand

    class RecordingProvider(FakeProvider):
        def __init__(self, responses):
            super().__init__(responses)
            self.seen: list[str] = []

        def complete(self, messages, tools, system, on_delta=None):
            self.seen.append(messages[-1].content)
            return super().complete(messages, tools, system, on_delta)

    provider = RecordingProvider([CompletionResult(content="done")])
    agent = Agent(
        provider=provider,
        tools=ToolRegistry(),
        session=make_session(tmp_path, monkeypatch),
        user_commands={"greet": UserCommand(name="greet", description="", body="Hello $1!")},
    )
    app = QuarkTUI(agent=agent, provider_label="fake/fake-model")

    async with app.run_test() as pilot:
        await pilot.press(*"/greet Ruben")
        await pilot.press("enter")
        assert await _wait_for(pilot, lambda: provider.seen)

        user_content = app.query_one(".bubble.user .content")
        assert "/greet Ruben" in str(user_content.render())

    assert provider.seen == ["Hello Ruben!"]


@pytest.mark.asyncio
async def test_tui_welcome_text_lists_custom_commands(tmp_path, monkeypatch):
    from quark.tui import QuarkTUI
    from quark.user_commands import UserCommand

    agent = Agent(
        provider=FakeProvider([]),
        tools=ToolRegistry(),
        session=make_session(tmp_path, monkeypatch),
        user_commands={"greet": UserCommand(name="greet", description="", body="Hello $1!")},
    )
    app = QuarkTUI(agent=agent, provider_label="fake/fake-model")

    async with app.run_test() as pilot:
        await pilot.pause()
        welcome = app.query_one(".welcome")
        assert "/greet" in str(welcome.render())


async def test_tui_undo_restores_files(tmp_path, monkeypatch):
    from quark.checkpoints import CheckpointStore
    from quark.message import ToolCall
    from quark.tools import default_registry
    from quark.tui import QuarkTUI

    ws = tmp_path / "ws"
    ws.mkdir()
    write = ToolCall(id="w", name="write_file", arguments={"path": "a.txt", "content": "x"})
    agent = Agent(
        provider=FakeProvider(
            [CompletionResult(content="", tool_calls=[write]), CompletionResult(content="written"), CompletionResult(content="s")]
        ),
        tools=default_registry(workspace=ws),
        session=make_session(tmp_path, monkeypatch),
        checkpoints=CheckpointStore(ws),
    )
    app = QuarkTUI(agent=agent, provider_label="fake/fake-model")

    async with app.run_test() as pilot:
        await pilot.press(*"write it")
        await pilot.press("enter")
        assert await _wait_for(pilot, lambda: not app._busy and len(agent.session.messages) == 4)
        assert (ws / "a.txt").exists()

        await pilot.press(*"/undo")
        await pilot.press("enter")
        assert await _wait_for(pilot, lambda: not (ws / "a.txt").exists())
        assert agent.session.messages == []
        # The log is cleared and re-mounted after the rewind, so the bubble may not be there yet.
        assert await _wait_for(
            pilot, lambda: any("Restored 1 file(s)" in c.source for c in app.query(".bubble.system .content"))
        ), [c.source for c in app.query(".bubble.system .content")]


@pytest.mark.asyncio
async def test_tui_always_allows_the_same_kind_of_request_until_it_closes(tmp_path, monkeypatch):
    import threading

    from quark.tools import default_registry
    from quark.tui import ApprovalScreen, QuarkTUI

    agent = Agent(
        provider=FakeProvider([]),
        tools=default_registry(workspace=tmp_path, allow_shell=True),
        session=make_session(tmp_path, monkeypatch),
    )
    app = QuarkTUI(agent=agent, provider_label="fake/fake-model")
    shell = agent.tools.get("run_shell")
    results = []
    async with app.run_test() as pilot:
        worker = threading.Thread(target=lambda: results.append(shell.run(command="echo one")))
        worker.start()
        assert await _wait_for(pilot, lambda: isinstance(app.screen, ApprovalScreen))
        await pilot.press("a")
        assert await _wait_for(pilot, lambda: bool(results))
        worker.join(5)
        second = threading.Thread(target=lambda: results.append(shell.run(command="echo two")))
        second.start()
        assert await _wait_for(pilot, lambda: len(results) == 2)  # no second question
        second.join(5)
    assert "one" in results[0] and "two" in results[1]


@pytest.mark.asyncio
async def test_tui_ctrl_c_stops_a_reply_and_quits_only_when_pressed_twice(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    async with app.run_test() as pilot:
        cancel = threading_event()
        app._cancel, app._busy = cancel, True
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert cancel.is_set() and app.is_running
        app._busy = False
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert app.is_running  # one press with nothing running only warns
        await pilot.press("ctrl+c")
        await pilot.pause()
    assert not app.is_running


def threading_event():
    import threading

    return threading.Event()


@pytest.mark.asyncio
async def test_tui_resume_lists_and_opens_another_session(tmp_path, monkeypatch):
    from quark.message import Message

    app = make_app(tmp_path, monkeypatch)
    other = Session("viaje")
    other.append(Message(role="user", content="planear el viaje"))
    other.save()
    async with app.run_test() as pilot:
        app._handle_command("/resume")
        await pilot.pause()
        from quark.tui import SessionPicker

        assert isinstance(app.screen, SessionPicker)
        app.screen.dismiss(None)
        await pilot.pause()
        app._handle_command("/resume viaje")
        await pilot.pause()
        assert app.agent.session.name == "viaje"
        assert [m.content for m in app.agent.session.messages] == ["planear el viaje"]


def test_angle_brackets_outside_code_are_kept_visible():
    from quark.tui import escape_html

    assert escape_html("Usage: /rewind <messages-back>") == "Usage: /rewind &lt;messages-back>"
    assert escape_html("use `Vec<String>` here") == "use `Vec<String>` here"
    assert escape_html("```\nx = a<b\n```\n<b>") == "```\nx = a<b\n```\n&lt;b>"


@pytest.mark.asyncio
async def test_tui_tell_it_what_to_do_refuses_with_a_note(tmp_path, monkeypatch):
    import threading

    from quark.tools import default_registry
    from quark.tui import ApprovalScreen, QuarkTUI

    agent = Agent(
        provider=FakeProvider([]),
        tools=default_registry(workspace=tmp_path, allow_shell=True),
        session=make_session(tmp_path, monkeypatch),
    )
    app = QuarkTUI(agent=agent, provider_label="fake/fake-model")
    results = []
    async with app.run_test() as pilot:
        worker = threading.Thread(target=lambda: results.append(agent.tools.execute("run_shell", {"command": "rm -r build"})))
        worker.start()
        assert await _wait_for(pilot, lambda: isinstance(app.screen, ApprovalScreen))
        await pilot.press("t")
        await pilot.pause()
        for key in "use make clean":  # letters, not y/a/n answers
            await pilot.press("space" if key == " " else key)
        assert isinstance(app.screen, ApprovalScreen)
        await pilot.press("enter")
        assert await _wait_for(pilot, lambda: bool(results))
        worker.join(5)
    assert results[0].startswith("Error: command rejected")
    assert results[0].endswith("said what to do instead: use make clean")


@pytest.mark.asyncio
async def test_tui_refuses_an_unanswered_permission_after_the_set_time(tmp_path, monkeypatch):
    import threading

    from quark.tools import default_registry
    from quark.tui import QuarkTUI

    monkeypatch.setenv("QUARK_APPROVAL_DENY_AFTER", "0.005")
    agent = Agent(
        provider=FakeProvider([]),
        tools=default_registry(workspace=tmp_path, allow_shell=True),
        session=make_session(tmp_path, monkeypatch),
    )
    app = QuarkTUI(agent=agent, provider_label="fake/fake-model")
    results = []
    async with app.run_test() as pilot:
        worker = threading.Thread(target=lambda: results.append(agent.tools.execute("run_shell", {"command": "echo x"})))
        worker.start()
        assert await _wait_for(pilot, lambda: bool(results))
        worker.join(5)
    assert "Nobody answered" in results[0]


async def test_tui_resume_picker_filters_and_opens_with_enter(tmp_path, monkeypatch):
    from quark.message import Message
    from quark.tui import SessionPicker

    app = make_app(tmp_path, monkeypatch)
    for name, text in (("viaje", "planear el viaje a Roma"), ("factura", "revisar la factura de luz")):
        other = Session(name)
        other.append(Message(role="user", content=text))
        other.save()
    async with app.run_test() as pilot:
        app._handle_command("/resume")
        await pilot.pause()
        assert isinstance(app.screen, SessionPicker)
        await pilot.press(*"luz")
        await pilot.pause()
        options = app.screen.query_one("#sessions")
        assert options.option_count == 1
        await pilot.press("enter")
        await pilot.pause()
        assert app.agent.session.name == "factura"


async def test_tui_bang_command_output_goes_with_the_next_message(tmp_path, monkeypatch):
    from quark.tui import PromptArea

    app = make_app(tmp_path, monkeypatch)
    app.agent.workspace = tmp_path
    (tmp_path / "nota.txt").write_text("x")
    seen = []
    original = app.agent.provider.complete

    def spy(messages, tools, system, on_delta=None):
        seen.append(messages[-1].content)
        return original(messages, tools, system, on_delta)

    app.agent.provider.complete = spy
    async with app.run_test() as pilot:
        prompt = app.query_one("#prompt", PromptArea)
        prompt.value = "!ls"
        await pilot.press("enter")
        for _ in range(50):
            await pilot.pause(0.05)
            if not app._busy:
                break
        assert app._shell_context and "nota.txt" in app._shell_context[0]
        prompt.value = "what files are there?"
        await pilot.press("enter")
        for _ in range(50):
            await pilot.pause(0.05)
            if seen:
                break
        assert 'command="ls"' in seen[0] and "nota.txt" in seen[0] and seen[0].endswith("what files are there?")
        assert not app._shell_context


@pytest.mark.asyncio
async def test_tui_always_in_this_project_saves_a_rule(tmp_path, monkeypatch):
    import threading

    from quark.permissions import Rules
    from quark.tools import default_registry
    from quark.tui import ApprovalScreen, QuarkTUI

    project = tmp_path / "project"
    project.mkdir()
    agent = Agent(
        provider=FakeProvider([]),
        tools=default_registry(workspace=project, allow_shell=True),
        session=make_session(tmp_path, monkeypatch),
    )
    app = QuarkTUI(agent=agent, provider_label="fake/fake-model")
    results = []
    async with app.run_test() as pilot:
        worker = threading.Thread(target=lambda: results.append(agent.tools.execute("run_shell", {"command": "echo hi there"})))
        worker.start()
        assert await _wait_for(pilot, lambda: isinstance(app.screen, ApprovalScreen))
        assert app.screen.rule == "run_shell(echo *)"
        await pilot.press("p")
        await pilot.pause()
        for _ in range(2):  # edit it: "echo *)" -> "echo h*)"
            await pilot.press("left")
        await pilot.press("h")
        await pilot.press("y")  # a letter in the box, not "Allow"
        assert isinstance(app.screen, ApprovalScreen)
        await pilot.press("backspace")
        await pilot.press("enter")
        assert await _wait_for(pilot, lambda: bool(results))
        worker.join(5)
        assert results[0].startswith("hi there")
        # Next time it isn't asked.
        assert agent.tools.execute("run_shell", {"command": "echo hello"}).startswith("hello")
    assert Rules(project).current()["user"]["allow"] == ["run_shell(echo h*)"]


async def test_the_palette_lists_quarks_commands_and_writes_the_one_picked(tmp_path, monkeypatch):
    from quark.tui import COMMAND_HELP, SLASH_COMMANDS, PromptArea, QuarkCommands

    assert set(SLASH_COMMANDS) <= set(COMMAND_HELP), "every command needs a line in the palette"
    app = make_app(tmp_path, monkeypatch)
    async with app.run_test() as pilot:
        provider = QuarkCommands(app.screen)
        hits = [hit async for hit in provider.search("conversation")]
        assert any("/new" in str(hit.match_display) for hit in hits)
        provider._write("/rename")
        await pilot.pause()
        assert app.query_one("#prompt", PromptArea).value == "/rename "
