import pytest

from notes import Note, Store


@pytest.fixture
def store():
    s = Store()
    s.put(Note("a", "Alpha", "first note about python", ["dev", "py"], ["b", "zz"]))
    s.put(Note("b", "Beta", "second note", ["dev"], ["a"]))
    s.put(Note("c", "Gamma", "", [], ["a"]))
    return s
