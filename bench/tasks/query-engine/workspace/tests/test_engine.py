import pytest

from minisql import Database, QueryError

PEOPLE = [
    {"id": 1, "name": "Ana", "city": "Madrid", "age": 34},
    {"id": 2, "name": "Luis", "city": "Sevilla", "age": 28},
    {"id": 3, "name": "Marta", "city": "Madrid", "age": 41},
]


@pytest.fixture
def db():
    return Database({"people": PEOPLE})


def test_select_star(db):
    assert db.query("SELECT * FROM people") == PEOPLE


def test_select_columns(db):
    assert db.query("select name, age from people") == [
        {"name": "Ana", "age": 34},
        {"name": "Luis", "age": 28},
        {"name": "Marta", "age": 41},
    ]


def test_where_equals(db):
    assert db.query("SELECT name FROM people WHERE city = 'Madrid'") == [{"name": "Ana"}, {"name": "Marta"}]


def test_errors(db):
    with pytest.raises(QueryError):
        db.query("SELECT * FROM nobody")
    with pytest.raises(QueryError):
        db.query("SELECT FROM people")
