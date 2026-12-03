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
