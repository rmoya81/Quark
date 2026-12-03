import pytest

from quark.commands import (
    format_status,
    format_tree,
    parse_clone_argument,
    parse_fork_argument,
    parse_rewind_argument,
)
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


def test_parse_clone_argument_requires_a_name():
    with pytest.raises(ValueError):
        parse_clone_argument("")


def test_parse_clone_argument_returns_the_name():
    assert parse_clone_argument("branch") == "branch"
    assert parse_clone_argument("branch ignored extra words") == "branch"


def test_format_tree_empty():
    assert format_tree([], current="default") == "No sessions in this workspace yet."


def test_format_tree_marks_roots_and_current():
    nodes = [
        {"name": "default", "parent": None, "relation": None, "at": None, "messages": 10, "mtime": 1},
        {"name": "other", "parent": None, "relation": None, "at": None, "messages": 3, "mtime": 2},
    ]
    text = format_tree(nodes, current="default")
    assert "default (10 message(s))  ← current" in text
    assert "other (3 message(s))" in text
    assert "other (3 message(s))  ← current" not in text


def test_format_tree_nests_forks_and_clones_under_their_parent():
    nodes = [
        {"name": "main", "parent": None, "relation": None, "at": None, "messages": 10, "mtime": 1},
        {"name": "branch-a", "parent": "main", "relation": "fork", "at": 4, "messages": 4, "mtime": 2},
        {"name": "branch-b", "parent": "main", "relation": "clone", "at": 10, "messages": 10, "mtime": 3},
    ]
    text = format_tree(nodes, current="branch-a")
    lines = text.splitlines()
    assert lines[0] == "main (10 message(s))"
    assert lines[1] == "├─ branch-a (fork @ 4 · 4 message(s))  ← current"
    assert lines[2] == "└─ branch-b (clone @ 10 · 10 message(s))"


def test_format_tree_treats_a_fork_of_a_deleted_session_as_its_own_root():
    nodes = [
        {"name": "orphan", "parent": "gone", "relation": "fork", "at": 2, "messages": 2, "mtime": 1},
    ]
    text = format_tree(nodes, current="orphan")
    assert text == "orphan (fork @ 2 · 2 message(s))  ← current"


def test_format_tree_shows_an_abandoned_branchs_summary_indented_under_it():
    nodes = [
        {"name": "main", "parent": None, "relation": None, "at": None, "messages": 3, "mtime": 1},
        {
            "name": "main-abandoned",
            "parent": "main",
            "relation": "abandoned",
            "at": 1,
            "summary": "Tried X, didn't work out.",
            "messages": 3,
            "mtime": 2,
        },
    ]
    text = format_tree(nodes, current="main")
    lines = text.splitlines()
    assert lines[0] == "main (3 message(s))  ← current"
    assert lines[1] == "└─ main-abandoned (abandoned @ 1 · 3 message(s))"
    assert lines[2] == '      "Tried X, didn\'t work out."'


def test_parse_rewind_argument_requires_a_number():
    with pytest.raises(ValueError):
        parse_rewind_argument("")


def test_parse_rewind_argument_rejects_non_numeric():
    with pytest.raises(ValueError):
        parse_rewind_argument("soon")


def test_parse_rewind_argument_rejects_zero_and_negative():
    with pytest.raises(ValueError):
        parse_rewind_argument("0")
    with pytest.raises(ValueError):
        parse_rewind_argument("-1")


def test_parse_rewind_argument_returns_the_count():
    assert parse_rewind_argument("3") == 3
    assert parse_rewind_argument("3 ignored") == 3
