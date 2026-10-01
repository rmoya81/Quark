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


def make_app(tmp_path, monkeypatch):
    from quark.tui import QuarkTUI

    session = make_session(tmp_path, monkeypatch)
    provider = FakeProvider([CompletionResult(content="hello from quark")])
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
    from textual.widgets import Footer, Header, Input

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


def test_tui_import_error_without_textual_gives_friendly_message(monkeypatch):
    import argparse

    from quark import cli

    # The documented way to simulate a missing module: sys.modules[name] = None
    # makes the import machinery raise ImportError regardless of any real
    # module already cached there from other tests in this file.
    monkeypatch.setitem(sys.modules, "quark.tui", None)

    with pytest.raises(RuntimeError, match=r"pip install 'quark-ai\[tui\]'"):
        cli.run_tui(argparse.Namespace())
