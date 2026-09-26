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
