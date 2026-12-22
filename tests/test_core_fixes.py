"""Fixes from the 2026-12 review of the core and the terminal: two front ends on one session,
/new keeping the old conversation, Esc before the first word, commands without a keyboard."""

import os
import threading
import time

import pytest
from pathlib import Path

from quark.agent import CANCELLED_TEXT, Agent
from quark.message import Message
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.tools.approval import approve_all
from quark.tools.base import ToolRegistry
from quark.tools.shell import RunShellTool


class SlowProvider(Provider):
    """Answers after `delay` seconds, or when `release` is set, without streaming before that."""

    name = "slow"

    def __init__(self, reply: str, delay: float = 0.0, release: threading.Event | None = None):
        super().__init__(api_key="x", model="slow")
        self.reply, self.delay, self.release = reply, delay, release
        self.started = threading.Event()

    def complete(self, messages, tools, system, on_delta=None):
        self.started.set()
        if self.release is not None:
            self.release.wait(10)
        else:
            time.sleep(self.delay)
        self.emit(on_delta, self.reply)
        return CompletionResult(content=self.reply)


def test_a_second_front_end_waits_for_the_turn_and_nothing_is_lost(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    release = threading.Event()
    slow = SlowProvider("long answer", release=release)
    first = Agent(provider=slow, tools=ToolRegistry(), session=Session("shared"))
    second = Agent(provider=SlowProvider("OK-B"), tools=ToolRegistry(), session=Session("shared"))
    notices = []
    second.on_notice = notices.append

    thread = threading.Thread(target=first.step, args=("count to sixty",))
    thread.start()
    assert slow.started.wait(5)
    other = threading.Thread(target=second.step, args=("just say OK-B",))
    other.start()
    time.sleep(0.5)
    assert other.is_alive() and notices  # waiting for the first turn, and told so
    release.set()
    thread.join(10)
    other.join(10)

    saved = [m.content for m in Session("shared").messages]
    assert saved == ["count to sixty", "long answer", "just say OK-B", "OK-B"]


def test_esc_while_waiting_for_another_turn_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    holder = Session("busy")
    cancel = threading.Event()
    agent = Agent(provider=SlowProvider("never"), tools=ToolRegistry(), session=Session("busy"))
    with holder.turn() as ready:
        assert ready
        threading.Timer(0.3, cancel.set).start()
        assert agent.step("hello", cancel=cancel) == CANCELLED_TEXT
    assert Session("busy").messages == []


def test_a_save_keeps_messages_another_process_added(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    mine = Session("s")
    mine.append(Message(role="user", content="one"))
    mine.append(Message(role="assistant", content="1"))
    mine.save()
    theirs = Session("s")
    theirs.append(Message(role="user", content="from telegram"))
    theirs.append(Message(role="assistant", content="hi"))
    time.sleep(0.01)
    theirs.save()

    mine.append(Message(role="user", content="from the terminal"))
    mine.save()

    contents = [m.content for m in Session("s").messages]
    assert contents == ["one", "1", "from telegram", "hi", "from the terminal"]
    assert [m.content for m in mine.messages] == contents


def test_a_rewritten_history_keeps_the_other_version_aside(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    mine = Session("s")
    mine.append(Message(role="user", content="one"))
    mine.save()
    theirs = Session("s")
    theirs.append(Message(role="assistant", content="theirs"))
    time.sleep(0.01)
    theirs.save()
    mine.messages = [Message(role="user", content="[summary] one")]  # e.g. compacted
    mine.save()

    assert [m.content for m in Session("s").messages] == ["[summary] one"]
    backups = list(tmp_path.glob(".s.conflict-*.json"))
    assert len(backups) == 1 and "theirs" in backups[0].read_text()


def test_unused_name_is_dated_and_free(tmp_path):
    first = Session.unused_name(tmp_path)
    assert first.startswith("chat-")
    (tmp_path / f"{first}.json").write_text("{}")
    assert Session.unused_name(tmp_path) == f"{first}-2"


def test_esc_stops_before_the_first_word(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    provider = SlowProvider("too late", delay=3)
    agent = Agent(provider=provider, tools=ToolRegistry(), session=Session("esc"))
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    start = time.monotonic()
    reply = agent.step("read this long prompt", cancel=cancel)
    assert time.monotonic() - start < 1.5
    assert reply == CANCELLED_TEXT
    time.sleep(3)  # the abandoned request ends; its words must not show up anywhere
    assert [m.content for m in Session("esc").messages] == ["read this long prompt", CANCELLED_TEXT]


@pytest.mark.skipif(os.name == "nt", reason="bash syntax")
def test_shell_commands_get_no_keyboard(tmp_path):
    tool = RunShellTool(Path(tmp_path), confirm=approve_all)
    start = time.monotonic()
    output = tool.run("read answer; echo got=[$answer]", timeout=20)
    assert time.monotonic() - start < 5
    assert "got=[]" in output
