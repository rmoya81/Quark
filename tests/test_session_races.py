"""Renames that race with other Quark processes: two renames to one name, a rename while another
front end is mid-turn on the session, and a rename while another front end is loading it."""

import json
import multiprocessing
import os
import sys
import threading

import pytest

import quark.session as session_module
from quark.message import Message
from quark.session import Session


def _saved(name: str, text: str) -> Session:
    session = Session(name)
    session.append(Message(role="user", content=text))
    session.save()
    return session


def _rename_in_child(sessions_dir, name, barrier, results):
    session_module.SESSIONS_DIR = sessions_dir
    real_replace = os.replace

    def slow_replace(src, dst):
        # Widens the gap between "is the name free?" and the move, as a busy disk would.
        if str(dst).endswith("taken.json"):
            threading.Event().wait(0.2)
        return real_replace(src, dst)

    session_module.os.replace = slow_replace
    session = Session(name)
    barrier.wait()
    try:
        session.rename("taken")
        results.put((name, "ok"))
    except FileExistsError:
        results.put((name, "exists"))


@pytest.mark.skipif(sys.platform == "win32", reason="fork start method")
def test_two_processes_renaming_to_the_same_name_lose_nothing(tmp_path, monkeypatch):
    directory = tmp_path / ".quark-sessions"
    names = ["one", "two", "three"]
    for name in names:
        _saved(name, f"conversation {name}")
    context = multiprocessing.get_context("fork")
    barrier, results = context.Barrier(len(names)), context.Queue()
    children = [
        context.Process(target=_rename_in_child, args=(session_module.SESSIONS_DIR, name, barrier, results))
        for name in names
    ]
    for child in children:
        child.start()
    for child in children:
        child.join(20)
    outcomes = dict(results.get(timeout=5) for _ in names)
    assert sorted(outcomes.values()) == ["exists", "exists", "ok"]
    texts = sorted(
        json.loads(path.read_text())["messages"][0]["content"] for path in directory.glob("*.json") if not path.name.startswith(".")
    )
    assert texts == sorted(f"conversation {name}" for name in names)  # every conversation is still there
    winner = next(name for name, outcome in outcomes.items() if outcome == "ok")
    assert Session("taken").messages[0].content == f"conversation {winner}"


def test_rename_during_another_front_ends_turn_keeps_one_conversation():
    busy = _saved("old", "first question")  # another front end, mid-turn on "old"
    Session("old").rename("new")  # this one renames it meanwhile
    busy.append(Message(role="assistant", content="answer written after the rename"))
    busy.save()  # the end of that turn
    assert Session.list_sessions() == ["new"]  # not split into "old" and "new"
    assert busy.name == "new"
    assert [m.content for m in Session("new").messages] == ["first question", "answer written after the rename"]


def test_deleted_session_does_not_come_back_when_another_front_end_saves():
    busy = _saved("old", "first question")
    renamer = Session("old")
    renamer.rename("new")
    renamer.path.unlink()  # deleted from the list
    busy.append(Message(role="assistant", content="late answer"))
    busy.save()
    busy.append(Message(role="user", content="the rest of that turn"))
    busy.save()
    assert Session.list_sessions() == []
    # Its next turn starts a fresh conversation (as load() already does for a deletion).
    busy.load()
    assert busy.messages == []
    busy.append(Message(role="user", content="new conversation"))
    busy.save()
    assert [m.content for m in Session("old").messages] == ["new conversation"]


def test_clear_then_save_still_writes_the_new_conversation():
    session = _saved("work", "old")
    session.clear()
    session.append(Message(role="user", content="fresh start"))
    session.save()
    assert [m.content for m in Session("work").messages] == ["fresh start"]


def test_loading_while_a_rename_moves_the_file_sees_the_new_name(monkeypatch):
    _saved("old", "keep me")
    real_replace = os.replace
    seen = {}

    def replace_then_load(src, dst):
        real_replace(src, dst)
        if str(dst).endswith("new.json") and "thread" not in seen:
            # Another front end opens the session right after the move.
            def load():
                other = Session("old")
                seen.update(name=other.name, messages=[m.content for m in other.messages])
                other.save()

            reader = seen["thread"] = threading.Thread(target=load)
            reader.start()
            reader.join(0.3)

    monkeypatch.setattr(session_module.os, "replace", replace_then_load)
    Session("old").rename("new")
    seen["thread"].join(5)
    monkeypatch.setattr(session_module.os, "replace", real_replace)
    assert seen["name"] == "new" and seen["messages"] == ["keep me"]
    assert Session.list_sessions() == ["new"]  # no empty "old" left behind


def test_renames_file_is_written_before_the_session_file_moves(monkeypatch):
    _saved("old", "x")
    real_replace = os.replace
    order = []

    def spy(src, dst):
        if str(dst).endswith("new.json"):
            file = session_module.workspace_dir(None) / Session.RENAMES_FILE
            renames = json.loads(file.read_text()) if file.is_file() else {}
            order.append(renames.get("old", {}).get("to"))
        return real_replace(src, dst)

    monkeypatch.setattr(session_module.os, "replace", spy)
    Session("old").rename("new")
    assert order == ["new"]


def test_rename_of_a_session_renamed_elsewhere_is_refused():
    stale = _saved("old", "x")
    Session("old").rename("elsewhere")
    with pytest.raises(FileNotFoundError):
        stale.rename("mine")
    assert Session.list_sessions() == ["elsewhere"]
