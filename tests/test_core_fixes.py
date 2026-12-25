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


# -- medium findings -----------------------------------------------------------------------


def test_chat_prints_a_final_reply_that_never_streamed(capsys):
    from quark.cli import _ChatTurn

    turn = _ChatTurn(stream=True)
    turn.delta("Working on it")
    turn.tool("read_file", {"path": "a.py"}, None)
    turn.tool("read_file", {"path": "a.py"}, "Error: a.py is not a file")
    turn.finish("Stopped: read_file was called 3 times with the same arguments and got the same result.")
    out = capsys.readouterr()
    assert "Stopped: read_file was called 3 times" in out.out
    assert "Read a file: a.py" in out.err and "✗ Error: a.py is not a file" in out.err

    turn = _ChatTurn(stream=True)
    turn.delta("partial answ")
    turn.finish("partial answ\n[stopped by the user]")
    assert capsys.readouterr().out.count("partial answ") == 1


def test_onboarding_skipped_when_the_provider_is_on_the_command_line(monkeypatch):
    import argparse

    from quark import cli

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("quark.onboarding.run_onboarding", lambda: (_ for _ in ()).throw(AssertionError("asked")))
    cli._maybe_run_onboarding("chat", argparse.Namespace(provider="custom", profile=None))


def test_onboarding_ctrl_d_exits_without_a_traceback(monkeypatch, capsys):
    import argparse

    import pytest

    from quark import cli

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)

    def eof():
        raise EOFError

    monkeypatch.setattr("quark.onboarding.run_onboarding", eof)
    with pytest.raises(SystemExit):
        cli._maybe_run_onboarding("chat", argparse.Namespace(provider=None, profile=None))
    assert "quark init" in capsys.readouterr().err


def test_edit_mode_ask_shows_the_change_and_can_refuse_it(tmp_path):
    from quark.tools import default_registry

    registry = default_registry(workspace=tmp_path, edit_mode="ask")
    asked = []
    for name in ("write_file", "edit_file", "delete_file", "delete_directory"):
        registry.get(name).confirm = lambda detail: asked.append(detail) or False
    assert "rejected" in registry.execute("write_file", {"path": "a.txt", "content": "hola"})
    assert not (tmp_path / "a.txt").exists()
    assert asked[0].startswith("create a.txt") and "hola" in asked[0]

    auto = default_registry(workspace=tmp_path)
    assert auto.execute("write_file", {"path": "a.txt", "content": "hola"}).startswith("Wrote")
    registry.execute("read_file", {"path": "a.txt"})
    assert "rejected" in registry.execute("edit_file", {"path": "a.txt", "old_text": "hola", "new_text": "adios"})
    assert "- hola" in asked[-1] and "+ adios" in asked[-1]
    assert (tmp_path / "a.txt").read_text() == "hola"


def test_edit_mode_auto_tools_are_not_routed_to_a_dialog(tmp_path):
    from quark.tools import default_registry
    from quark.tools.approval import approve_all

    tool = default_registry(workspace=tmp_path).get("write_file")
    assert tool.confirm is approve_all  # front ends only take over tools that ask


def test_edit_file_accepts_the_same_change_sent_twice(tmp_path):
    from quark.tools import default_registry

    registry = default_registry(workspace=tmp_path)
    (tmp_path / "calc.py").write_text("return a - b\n")
    registry.execute("read_file", {"path": "calc.py"})
    same = {"old_text": "a - b", "new_text": "a + b"}
    assert registry.execute("edit_file", {"path": "calc.py", **same, "edits": [same]}) == "Edited calc.py"


def test_edit_file_reads_a_pair_plus_edits_as_this_one_and_then_these(tmp_path):
    # Seen with Qwen2.5-3B: the pair is the first change and edits are more changes.
    from quark.tools import default_registry

    registry = default_registry(workspace=tmp_path)
    (tmp_path / "shop.py").write_text(
        "def subtotal(item: Item) -> float:\n    return item.price * item.quantity\n"
    )
    registry.execute("read_file", {"path": "shop.py"})
    result = registry.execute(
        "edit_file",
        {
            "path": "shop.py",
            "old_text": "def subtotal(item: Item) -> float:",
            "new_text": "def subtotal(item: Item, discount: float) -> float:",
            "edits": [
                {"old_text": "return item.price * item.quantity", "new_text": "return item.price * item.quantity * (1 - discount)"},
                {"old_text": "def subtotal(item: Item) -> float:", "new_text": "def subtotal(item: Item, discount: float) -> float:"},
            ],
        },
    )
    assert result == "Edited shop.py (2 edits)" or result.startswith("Edited shop.py")
    assert (tmp_path / "shop.py").read_text() == (
        "def subtotal(item: Item, discount: float) -> float:\n"
        "    return item.price * item.quantity * (1 - discount)\n"
    )


def test_web_search_tries_again_after_a_dropped_connection(monkeypatch):
    import httpx

    from quark.tools import web

    calls = []

    def flaky(query):
        calls.append(query)
        if len(calls) == 1:
            raise httpx.ConnectError("Connection reset by peer")
        return [{"title": "T", "url": "https://x", "snippet": "s"}]

    monkeypatch.setattr(web, "_search_duckduckgo", flaky)
    monkeypatch.setattr(web.time, "sleep", lambda s: None)
    monkeypatch.delenv("QUARK_SEARCH_BACKEND", raising=False)
    assert "https://x" in web.WebSearchTool().run("q")
    assert len(calls) == 2
