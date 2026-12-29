import os
import time

import pytest

from quark.message import Message
from quark.session import Session


def test_session_persists_across_instances(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("test")
    session.append(Message(role="user", content="hello"))
    session.save()

    reloaded = Session("test")
    assert len(reloaded.messages) == 1
    assert reloaded.messages[0].content == "hello"


def test_session_clear_removes_file(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("test2")
    session.append(Message(role="user", content="hi"))
    session.save()
    session.clear()

    assert session.messages == []
    assert not session.path.is_file()


def test_list_sessions(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    Session("a").save()
    Session("b").save()

    assert Session.list_sessions() == ["a", "b"]


def test_session_usage_accumulates_per_provider_model_and_persists(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("usage-test")
    session.record_usage("anthropic/claude-sonnet", 100, 20)
    session.record_usage("anthropic/claude-sonnet", 50, 10)
    session.record_usage("ollama/llama3.2", 30, 5)
    session.save()

    reloaded = Session("usage-test")
    assert reloaded.usage["anthropic/claude-sonnet"] == {"input": 150, "output": 30, "requests": 2}
    assert reloaded.usage["ollama/llama3.2"] == {"input": 30, "output": 5, "requests": 1}


def test_session_clear_resets_usage(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("usage-clear")
    session.record_usage("anthropic/claude-sonnet", 10, 10)
    session.save()
    session.clear()

    assert session.usage == {}


def test_fork_copies_messages_and_usage_into_a_new_saved_session(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    session.append(Message(role="user", content="hi"))
    session.append(Message(role="assistant", content="hello"))
    session.record_usage("anthropic/claude-sonnet", 10, 5)
    session.save()

    forked = session.fork("branch")

    assert forked.name == "branch"
    assert [m.content for m in forked.messages] == ["hi", "hello"]
    assert forked.usage == session.usage
    reloaded = Session("branch")
    assert [m.content for m in reloaded.messages] == ["hi", "hello"]


def test_fork_keeps_only_the_first_n_messages(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    for text in ("one", "two", "three", "four"):
        session.append(Message(role="user", content=text))
    session.save()

    forked = session.fork("branch", keep=2)

    assert [m.content for m in forked.messages] == ["one", "two"]
    assert [m.content for m in session.messages] == ["one", "two", "three", "four"]


def test_fork_is_independent_of_the_original(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    session.append(Message(role="user", content="hi"))
    session.save()
    forked = session.fork("branch")

    forked.append(Message(role="user", content="only on the branch"))
    forked.save()

    reloaded_main = Session("main")
    assert [m.content for m in reloaded_main.messages] == ["hi"]


def test_fork_refuses_to_overwrite_an_existing_session_without_force(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    session.append(Message(role="user", content="hi"))
    session.save()
    Session("branch").save()

    try:
        session.fork("branch")
        assert False, "expected FileExistsError"
    except FileExistsError:
        pass

    session.fork("branch", force=True)  # does not raise


def test_fork_validates_the_new_name(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    session.save()

    try:
        session.fork("not a valid name!")
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_fork_records_the_parent_and_branch_point(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    for text in ("one", "two", "three"):
        session.append(Message(role="user", content=text))
    session.save()

    forked = session.fork("branch", keep=2)

    assert forked.parent == {"name": "main", "relation": "fork", "at": 2}
    reloaded = Session("branch")
    assert reloaded.parent == {"name": "main", "relation": "fork", "at": 2}


def test_new_session_has_no_parent(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    assert Session("default").parent is None


def test_clone_copies_the_whole_active_branch_and_tags_itself_a_clone(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    for text in ("one", "two", "three"):
        session.append(Message(role="user", content=text))
    session.save()

    cloned = session.clone("copy")

    assert [m.content for m in cloned.messages] == ["one", "two", "three"]
    assert cloned.parent == {"name": "main", "relation": "clone", "at": 3}


def test_clone_is_independent_of_the_original(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    session.append(Message(role="user", content="hi"))
    session.save()
    cloned = session.clone("copy")

    cloned.append(Message(role="user", content="only on the clone"))
    cloned.save()

    reloaded_main = Session("main")
    assert [m.content for m in reloaded_main.messages] == ["hi"]


def test_tree_on_an_empty_workspace_returns_no_nodes(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    assert Session.tree(tmp_path / "nonexistent") == []


def test_tree_reports_every_session_with_its_lineage_and_message_count(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    main = Session("main")
    main.append(Message(role="user", content="hi"))
    main.save()
    main.fork("branch", keep=1)
    main.clone("copy")

    nodes = {n["name"]: n for n in Session.tree(tmp_path)}

    assert nodes["main"]["parent"] is None
    assert nodes["main"]["messages"] == 1
    assert nodes["branch"] == {
        "name": "branch",
        "title": "hi",
        "parent": "main",
        "relation": "fork",
        "at": 1,
        "summary": None,
        "messages": 1,
        "mtime": nodes["branch"]["mtime"],
        "mark": None,
    }
    assert nodes["copy"]["relation"] == "clone"


def test_rewind_archives_the_dropped_tail_and_truncates_in_place(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    for text in ("one", "two", "three", "four"):
        session.append(Message(role="user", content=text))
    session.save()

    abandoned = session.rewind(2)

    assert [m.content for m in session.messages] == ["one", "two"]
    assert abandoned.name == "main-abandoned"
    assert [m.content for m in abandoned.messages] == ["one", "two", "three", "four"]
    assert abandoned.parent == {"name": "main", "relation": "abandoned", "at": 2, "summary": None}
    on_disk = Session("main-abandoned")
    assert [m.content for m in on_disk.messages] == ["one", "two", "three", "four"]


def test_rewind_does_not_save_the_rewound_session_itself(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    session.append(Message(role="user", content="one"))
    session.append(Message(role="user", content="two"))
    session.save()
    session.rewind(1)

    reloaded = Session("main")
    assert [m.content for m in reloaded.messages] == ["one", "two"]  # caller must save() to persist


def test_rewind_zero_is_a_no_op(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    session.append(Message(role="user", content="one"))
    session.save()

    assert session.rewind(0) is None
    assert [m.content for m in session.messages] == ["one"]


def test_rewind_more_than_available_raises(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    session.append(Message(role="user", content="one"))
    session.save()

    with pytest.raises(ValueError):
        session.rewind(5)


def test_rewind_names_second_abandoned_branch_uniquely(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    for text in ("one", "two", "three"):
        session.append(Message(role="user", content=text))
    session.save()

    first = session.rewind(1)
    session.append(Message(role="user", content="two-b"))
    second = session.rewind(1)

    assert first.name == "main-abandoned"
    assert second.name == "main-abandoned-2"


def test_set_abandoned_summary_persists_it(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("main")
    session.append(Message(role="user", content="one"))
    session.append(Message(role="user", content="two"))
    session.save()
    abandoned = session.rewind(1)

    abandoned.set_abandoned_summary("Tried X, didn't work out.")

    reloaded = Session(abandoned.name)
    assert reloaded.parent["summary"] == "Tried X, didn't work out."


def test_set_abandoned_summary_is_a_no_op_without_a_parent(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)

    session = Session("standalone")
    session.set_abandoned_summary("shouldn't be stored anywhere")  # no parent, so nothing to attach it to

    assert session.parent is None


def test_a_session_deleted_elsewhere_does_not_come_back(tmp_path):
    here, bot = Session("shared", workspace=tmp_path), Session("shared", workspace=tmp_path)
    here.append(Message(role="user", content="secret"))
    here.save()
    bot.load()
    assert [m.content for m in bot.messages] == ["secret"]
    here.path.unlink()
    bot.load()  # what every turn does first
    assert bot.messages == [] and bot.usage == {}
    bot.append(Message(role="user", content="new"))
    bot.load()  # never saved since: nothing was deleted, so nothing is dropped
    assert [m.content for m in bot.messages] == ["new"]


def test_new_conversation_in_an_archived_session_is_not_archived(tmp_path):
    session = Session("idea", workspace=tmp_path)
    session.save()
    for mark, kept in (("archived", None), ("pinned", "pinned")):
        Session.set_mark(session.directory, "idea", mark)
        session.clear()
        assert Session.marks(session.directory).get("idea") == kept


def _saved(tmp_path, name, *messages):
    session = Session(name, workspace=tmp_path)
    session.messages = [Message(role=role, content=content) for role, content in messages]
    session.save()
    return session


def test_search_by_name_and_content_ignoring_case_and_accents(tmp_path):
    directory = _saved(tmp_path, "Deploy-notes", ("user", "nothing here")).directory
    _saved(tmp_path, "chat-1", ("user", "x " * 100 + "La CONFIGURACIÓN\n del  servidor " + "y " * 100))
    _saved(tmp_path, "chat-2", ("assistant", "die Straße ist lang"))
    _saved(tmp_path, "chat-3", ("system", "zebra"), ("tool", "zebra"), ("user", "hi"))

    found = lambda query: [r["name"] for r in Session.search(directory, query)]
    assert found("deploy") == ["Deploy-notes"]
    assert Session.search(directory, "deploy")[0]["snippet"] is None  # only the name matched
    for query in ("configuracion del servidor", "Configuración", "CONFIGURACIO\u0301N"):
        assert found(query) == ["chat-1"]
    snippet = Session.search(directory, "configuracion")[0]["snippet"]
    assert "La CONFIGURACIÓN del servidor" in snippet and snippet.startswith("\u2026") and snippet.endswith("\u2026")
    assert len(snippet) < 130
    assert found("strasse") == ["chat-2"]
    assert Session.search(directory, "strasse")[0]["snippet"] == "die Straße ist lang"
    assert found("zebra") == []  # neither tool output nor the system prompt
    assert found("  ") == []


def test_search_includes_attached_text_but_not_the_tags(tmp_path):
    block = '<attached_file name="plan.txt">\nthe secret ingredient\n</attached_file>'
    directory = _saved(tmp_path, "chat", ("user", f"read this\n\n{block}")).directory
    assert Session.search(directory, "plan")[0]["snippet"] == "read this plan.txt the secret ingredient"
    assert Session.search(directory, "attached_file") == []


def test_search_marks_pinned_and_archived_and_lists_name_matches_first(tmp_path):
    directory = _saved(tmp_path, "apple", ("user", "hi")).directory
    pinned = _saved(tmp_path, "one", ("user", "an apple"))
    archived = _saved(tmp_path, "two", ("user", "apple pie"))
    os.utime(directory / "apple.json", (1, 1))
    os.utime(pinned.path, (2, 2))
    os.utime(archived.path, (3, 3))
    Session.set_mark(directory, "one", "pinned")
    Session.set_mark(directory, "two", "archived")
    assert [(r["name"], r["mark"]) for r in Session.search(directory, "apple")] == [
        ("apple", None), ("two", "archived"), ("one", "pinned"),
    ]


def test_search_skips_damaged_files_and_never_writes(tmp_path):
    directory = _saved(tmp_path, "good", ("user", "needle")).directory
    bad = {
        "cut.json": b'{"messages": [{"role": "user", "content": "needle"',
        "binary.json": b"\xff\xfe needle",
        "list.json": b'["needle"]',
        "odd.json": b'{"messages": ["needle"]}',
        "parts.json": b'{"messages": [{"role": "user", "content": ["needle"]}]}',
        "old.corrupt.json": b'{"messages": [{"role": "user", "content": "needle"}]}',
    }
    for name, data in bad.items():
        (directory / name).write_bytes(data)
    (directory / "folder.json").mkdir()

    def state():
        return {p.name: (p.stat().st_mtime_ns, p.is_file() and p.read_bytes()) for p in directory.iterdir()}

    before = state()
    assert [r["name"] for r in Session.search(directory, "needle")] == ["good"]
    assert state() == before
    assert Session.search(tmp_path / "missing", "needle") == []


def test_search_for_a_lone_accent_finds_nothing(tmp_path):
    directory = _saved(tmp_path, "chat", ("user", "two words")).directory
    for query in ("\u00b4", "\u00a8", "\u00af", "\u00b4 \u00b4"):
        assert Session.search(directory, query) == []


def test_search_snippet_keeps_the_match_near_its_start(tmp_path):
    directory = _saved(tmp_path, "chat", ("user", "start " + "W" * 40 + " needle end")).directory
    assert Session.search(directory, "needle")[0]["snippet"].index("needle") <= 13


def test_search_gives_up_when_stale(tmp_path):
    directory = _saved(tmp_path, "chat", ("user", "needle")).directory
    assert Session.search(directory, "needle", stale=lambda: True) is None


def test_tree_skips_session_files_that_are_not_objects(tmp_path):
    (tmp_path / "list.json").write_text("[1, 2]", encoding="utf-8")
    (tmp_path / "odd.json").write_text('{"parent": "x", "messages": 5}', encoding="utf-8")
    (tmp_path / "ok.json").write_text('{"messages": []}', encoding="utf-8")
    names = {node["name"]: node for node in Session.tree(tmp_path)}
    assert set(names) == {"odd", "ok"}
    assert names["odd"]["messages"] == 0 and names["odd"]["parent"] is None


def test_concurrent_set_mark_loses_no_marks(tmp_path):
    import threading

    names = [f"s{i}" for i in range(40)]
    threads = [threading.Thread(target=Session.set_mark, args=(tmp_path, n, "pinned")) for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert set(Session.marks(tmp_path)) == set(names)


def test_set_mark_is_safe_across_processes(tmp_path):
    import subprocess, sys

    code = "import sys; from pathlib import Path; from quark.session import Session; Session.set_mark(Path(sys.argv[1]), sys.argv[2], 'archived')"
    procs = [subprocess.Popen([sys.executable, "-c", code, str(tmp_path), f"p{i}"]) for i in range(12)]
    for p in procs:
        assert p.wait() == 0
    assert len(Session.marks(tmp_path)) == 12


def test_search_gives_up_inside_a_big_session_and_skips_oversized_ones(tmp_path, monkeypatch):
    import json
    from quark import session as mod

    (tmp_path / "big.json").write_text(json.dumps({"messages": [{"role": "user", "content": "x"}] * 50}), encoding="utf-8")
    calls = []

    def stale():
        calls.append(1)
        return len(calls) > 3

    assert Session.search(tmp_path, "zzz", stale) is None
    assert len(calls) < 10  # not 50: it checks between messages, not only between files
    monkeypatch.setattr(mod, "SEARCH_MAX_BYTES", 10)
    (tmp_path / "needle.json").write_text(json.dumps({"messages": [{"role": "user", "content": "needle"}]}), encoding="utf-8")
    found = Session.search(tmp_path, "needle")
    assert [r["name"] for r in found] == ["needle"] and found[0]["snippet"] is None  # name only


def test_rename_refuses_names_that_would_vanish(tmp_path):
    from quark.session import validate_name

    for bad in ("algo.corrupt", "x.corrupt", "name\n", "a b", ""):
        with pytest.raises(ValueError):
            validate_name(bad)
    assert validate_name("algo.corrupt2") == "algo.corrupt2"


def test_search_finds_sessions_the_list_shows(tmp_path):
    import json

    (tmp_path / "weird name.json").write_text(json.dumps({"messages": [{"role": "user", "content": "needle"}]}), encoding="utf-8")
    assert [n["name"] for n in Session.tree(tmp_path)] == ["weird name"]
    assert [r["name"] for r in Session.search(tmp_path, "needle")] == ["weird name"]


def test_first_words_makes_a_one_line_title_from_the_first_message():
    from quark.session import first_words

    assert first_words(None) is None and first_words([]) is None
    messages = [
        {"role": "system", "content": "x"},
        {"role": "user", "content": '<attached_file name="a.txt">secret</attached_file>\n  Fix   the\nlogin  bug'},
    ]
    assert first_words(messages) == "Fix the login bug"
    assert first_words([{"role": "user", "content": "word " * 40}]).endswith("…")
    assert len(first_words([{"role": "user", "content": "word " * 40}])) <= 60


def test_a_title_after_compaction_is_what_was_said_not_the_summary():
    from quark.session import first_words

    compacted = [
        {"role": "system", "content": "x"},
        # The summary is the model's text and may carry a "---" line of its own.
        {"role": "user", "content": "[Earlier conversation summary]\nWe fixed login.\n\n---\n\nThen tests.\n\n---\n\nNow add the dark theme"},
    ]
    assert first_words(compacted) == "Now add the dark theme"
    # A Momentum reminder that got the summary is still Quark's, not the person's.
    reminder = {"role": "user", "content": "[Earlier conversation summary]\nS\n\n---\n\n[Momentum] keep going"}
    assert first_words([reminder, {"role": "user", "content": "Real ask"}]) == "Real ask"


@pytest.mark.parametrize(
    "said, title",
    [
        (["Hola"], "Hola"),  # nothing better to say
        (["Hola", "arregla el login"], "arregla el login"),
        (["Hola, mira el login por favor"], "Mira el login por favor"),
        (["¡Buenas tardes! ¿qué tal va el build?"], "¿Qué tal va el build?"),
        (["Hi Quark, fix the tests"], "Fix the tests"),
        (["Bon dia! Revisa els avisos"], "Revisa els avisos"),
        (["Holanda es bonita"], "Holanda es bonita"),  # a word that starts like one isn't one
    ],
)
def test_a_title_leaves_greetings_out(said, title):
    from quark.session import first_words

    assert first_words([{"role": "user", "content": text} for text in said]) == title


def test_new_messages_keep_when_they_were_said(tmp_path, monkeypatch):
    from quark.server import message_to_wire

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    session = Session("dias")
    session.append(Message(role="user", content="hola"))
    said = session.messages[0].at
    assert said is not None and abs(said - time.time()) < 5
    session.save()
    again = Session("dias")
    again.load()
    assert again.messages[0].at == said
    assert message_to_wire(again.messages[0])["at"] == int(said * 1000)
    # A message saved before Quark kept times has none, on disk and on the wire: no made-up dates.
    old = Message.from_dict({"role": "user", "content": "antes"})
    assert old.at is None and "at" not in old.to_dict() and "at" not in message_to_wire(old)
