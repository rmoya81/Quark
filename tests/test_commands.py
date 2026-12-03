import pytest

from quark.commands import format_status, parse_fork_argument
from quark.message import Message
from quark.session import Session


class FakeAgent:
    def __init__(self, tokens, estimated, fraction, cost):
        self._tokens = tokens
        self._estimated = estimated
        self._fraction = fraction
        self._cost = cost

    def context_tokens(self):
        return self._tokens

    def context_is_estimated(self):
        return self._estimated

    def context_fraction(self):
        return self._fraction

    def session_cost(self):
        return self._cost


def test_format_status_with_everything_known():
    agent = FakeAgent(12_345, False, 0.618, 0.0421)
    assert format_status(agent) == "12,345 tokens (62%) · $0.0421"


def test_format_status_estimated_tokens_marker():
    agent = FakeAgent(100, True, None, None)
    assert format_status(agent) == "~100 tokens"


def test_format_status_without_a_known_cost():
    agent = FakeAgent(100, False, 0.5, None)
    assert format_status(agent) == "100 tokens (50%)"


def test_format_status_without_compaction_enabled():
    agent = FakeAgent(100, False, None, 1.5)
    assert format_status(agent) == "100 tokens · $1.5000"


def test_format_status_caps_percent_display_at_999(tmp_path):
    agent = FakeAgent(100, False, 12.0, None)
    assert format_status(agent) == "100 tokens (999%)"


def test_parse_fork_argument_requires_a_name():
    with pytest.raises(ValueError):
        parse_fork_argument(Session.__new__(Session), "")


def test_parse_fork_argument_no_back_keeps_everything(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    session = Session("s")
    session.append(Message(role="user", content="hi"))

    name, keep = parse_fork_argument(session, "branch")

    assert (name, keep) == ("branch", None)


def test_parse_fork_argument_with_back_computes_keep(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    session = Session("s")
    for text in ("a", "b", "c", "d"):
        session.append(Message(role="user", content=text))

    name, keep = parse_fork_argument(session, "branch 1")

    assert (name, keep) == ("branch", 3)


def test_parse_fork_argument_back_past_the_start_clamps_to_zero(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    session = Session("s")
    session.append(Message(role="user", content="a"))

    name, keep = parse_fork_argument(session, "branch 99")

    assert (name, keep) == ("branch", 0)


def test_parse_fork_argument_rejects_non_numeric_back():
    session = Session.__new__(Session)
    session.messages = []
    with pytest.raises(ValueError):
        parse_fork_argument(session, "branch soon")


def test_parse_fork_argument_rejects_negative_back():
    session = Session.__new__(Session)
    session.messages = []
    with pytest.raises(ValueError):
        parse_fork_argument(session, "branch -1")
