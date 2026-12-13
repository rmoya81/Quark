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
