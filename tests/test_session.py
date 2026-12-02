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
