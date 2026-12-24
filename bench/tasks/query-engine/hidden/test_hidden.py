import pytest

from minisql import Database, QueryError

PEOPLE = [
    {"id": 1, "name": "Ana", "city": "Madrid", "age": 34, "score": 7.5},
    {"id": 2, "name": "Luis", "city": "Sevilla", "age": 28, "score": None},
    {"id": 3, "name": "Marta", "city": "Madrid", "age": 41, "score": 9.0},
    {"id": 4, "name": "O'Neil", "city": None, "age": None, "score": 6.0},
    {"id": 5, "name": "Bea", "city": "Sevilla", "age": 34},  # no score key: NULL
    {"id": 6, "name": "Ana", "city": "Bilbao", "age": 19, "score": 8.0},
]


@pytest.fixture
def db():
    return Database({"people": PEOPLE, "empty": []})


def ids(rows):
    return [r["id"] for r in rows]


# Rule 1: result keys
def test_keys_follow_select_list(db):
    assert db.query("SELECT name AS who, id FROM people WHERE id = 1") == [{"who": "Ana", "id": 1}]
    rows = db.query("select count(*), sum( age ), Avg(score) as avg_score from people")
    assert list(rows[0]) == ["COUNT(*)", "SUM(age)", "avg_score"]


# Rule 2: conditions
@pytest.mark.parametrize(
    "where, expected",
    [
        ("age > 30", [1, 3, 5]),
        ("age >= 34", [1, 3, 5]),
        ("age < 34", [2, 6]),
        ("age <= 28", [2, 6]),
        ("age != 34", [2, 3, 6]),
        ("age <> 34", [2, 3, 6]),
        ("name = 'Ana'", [1, 6]),
        ("name = 'O''Neil'", [4]),
        ("score > 7", [1, 3, 6]),
        ("score = 9", [3]),
        ("age > 30 AND city = 'Madrid'", [1, 3]),
        ("city = 'Bilbao' OR age > 40", [3, 6]),
        ("city = 'Bilbao' OR city = 'Sevilla' AND age > 30", [5, 6]),
        ("(city = 'Bilbao' OR city = 'Sevilla') AND age > 20", [2, 5]),
        ("NOT city = 'Madrid' AND age > 20", [2, 5]),
        ("NOT (city = 'Madrid' OR city = 'Sevilla')", [4, 6]),
        ("id IN (2, 4, 9)", [2, 4]),
        ("city IN ('Madrid', 'Bilbao')", [1, 3, 6]),
        ("name LIKE 'A%'", [1, 6]),
        ("name LIKE '%a'", [1, 3, 5, 6]),
        ("name LIKE '_u%'", [2]),
        ("name LIKE 'a%'", []),
        ("name LIKE 'Ana'", [1, 6]),
        ("name LIKE 'An'", []),
        ("name LIKE '%'", [1, 2, 3, 4, 5, 6]),
        ("city IS NULL", [4]),
        ("city IS NOT NULL", [1, 2, 3, 5, 6]),
        ("score IS NULL", [2, 5]),
        ("age > id", [1, 2, 3, 5, 6]),
        ("id = age", []),
        ("select_me = 1 OR id = 1", None),  # unknown column: error
    ],
)
def test_where(db, where, expected):
    sql = f"SELECT id FROM people WHERE {where}"
    if expected is None:
        with pytest.raises(QueryError):
            db.query(sql)
    else:
        assert ids(db.query(sql)) == expected


def test_keywords_case_insensitive(db):
    assert ids(db.query("select id from people where age > 30 and not city = 'Madrid' order by id desc limit 1")) == [5]


# Rule 3: NULL
def test_null_comparisons_are_false(db):
    assert ids(db.query("SELECT id FROM people WHERE age = NULL")) == []
    assert ids(db.query("SELECT id FROM people WHERE NOT (age = NULL)")) == [1, 2, 3, 4, 5, 6]
    assert ids(db.query("SELECT id FROM people WHERE NOT (age > 30)")) == [2, 4, 6]
    assert ids(db.query("SELECT id FROM people WHERE NOT city IN ('Madrid')")) == [2, 4, 5, 6]
    assert ids(db.query("SELECT id FROM people WHERE NOT city LIKE 'M%'")) == [2, 4, 5, 6]
    assert ids(db.query("SELECT id FROM people WHERE score < 100")) == [1, 3, 4, 6]


def test_missing_key_reads_as_null(db):
    assert db.query("SELECT id, score FROM people WHERE id = 5") == [{"id": 5, "score": None}]


# Rule 4: aggregates
def test_aggregates_without_group(db):
    [row] = db.query("SELECT COUNT(*), COUNT(age), COUNT(score), SUM(age), MIN(age), MAX(age), AVG(age), MIN(name), MAX(score) FROM people")
    assert row == {
        "COUNT(*)": 6,
        "COUNT(age)": 5,
        "COUNT(score)": 4,
        "SUM(age)": 156,
        "MIN(age)": 19,
        "MAX(age)": 41,
        "AVG(age)": 31.2,
        "MIN(name)": "Ana",
        "MAX(score)": 9.0,
    }


def test_avg_is_float(db):
    [row] = db.query("SELECT AVG(age) FROM people WHERE age = 34")
    assert row["AVG(age)"] == 34.0 and isinstance(row["AVG(age)"], float)


def test_aggregates_of_nothing(db):
    assert db.query("SELECT COUNT(*), COUNT(age), SUM(age), AVG(age), MIN(age), MAX(age) FROM people WHERE id > 100") == [
        {"COUNT(*)": 0, "COUNT(age)": 0, "SUM(age)": None, "AVG(age)": None, "MIN(age)": None, "MAX(age)": None}
    ]
    assert db.query("SELECT COUNT(*), SUM(x) FROM empty") == [{"COUNT(*)": 0, "SUM(x)": None}]
    assert db.query("SELECT SUM(age) FROM people WHERE age IS NULL") == [{"SUM(age)": None}]


# Rule 5: grouping
def test_group_by(db):
    assert db.query("SELECT city, COUNT(*) AS n, AVG(age) FROM people GROUP BY city") == [
        {"city": "Madrid", "n": 2, "AVG(age)": 37.5},
        {"city": "Sevilla", "n": 2, "AVG(age)": 31.0},
        {"city": None, "n": 1, "AVG(age)": None},
        {"city": "Bilbao", "n": 1, "AVG(age)": 19.0},
    ]


def test_group_by_several_columns_and_unselected(db):
    assert db.query("SELECT COUNT(*) FROM people GROUP BY name") == [{"COUNT(*)": 2}, {"COUNT(*)": 1}, {"COUNT(*)": 1}, {"COUNT(*)": 1}, {"COUNT(*)": 1}]
    assert db.query("SELECT city, age, COUNT(*) FROM people WHERE city IS NOT NULL GROUP BY city, age") == [
        {"city": "Madrid", "age": 34, "COUNT(*)": 1},
        {"city": "Sevilla", "age": 28, "COUNT(*)": 1},
        {"city": "Madrid", "age": 41, "COUNT(*)": 1},
        {"city": "Sevilla", "age": 34, "COUNT(*)": 1},
        {"city": "Bilbao", "age": 19, "COUNT(*)": 1},
    ]


def test_group_by_without_aggregates_gives_distinct(db):
    assert db.query("SELECT city FROM people GROUP BY city") == [{"city": "Madrid"}, {"city": "Sevilla"}, {"city": None}, {"city": "Bilbao"}]


def test_group_by_empty_result(db):
    assert db.query("SELECT city, COUNT(*) FROM people WHERE id > 100 GROUP BY city") == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT name, COUNT(*) FROM people",
        "SELECT name, COUNT(*) FROM people GROUP BY city",
        "SELECT * FROM people GROUP BY city",
    ],
)
def test_group_misuse(db, sql):
    with pytest.raises(QueryError):
        db.query(sql)


# Rule 6: ORDER BY
def test_order_by(db):
    assert ids(db.query("SELECT id FROM people ORDER BY age")) == [4, 6, 2, 1, 5, 3]
    assert ids(db.query("SELECT id FROM people ORDER BY age DESC")) == [3, 1, 5, 2, 6, 4]
    assert ids(db.query("SELECT id FROM people ORDER BY age ASC, name DESC")) == [4, 6, 2, 5, 1, 3]
    assert ids(db.query("SELECT id FROM people ORDER BY name, id DESC")) == [6, 1, 5, 2, 3, 4]
    assert ids(db.query("SELECT id FROM people ORDER BY score DESC")) == [3, 6, 1, 4, 2, 5]
    assert db.query("SELECT name AS who FROM people WHERE city = 'Madrid' ORDER BY who DESC") == [{"who": "Marta"}, {"who": "Ana"}]


def test_order_by_aggregate_and_alias(db):
    assert db.query("SELECT city, COUNT(*) FROM people GROUP BY city ORDER BY COUNT(*) DESC, city") == [
        {"city": "Madrid", "COUNT(*)": 2},
        {"city": "Sevilla", "COUNT(*)": 2},
        {"city": None, "COUNT(*)": 1},
        {"city": "Bilbao", "COUNT(*)": 1},
    ]
    assert db.query("SELECT city, MAX(age) AS oldest FROM people WHERE city IS NOT NULL GROUP BY city ORDER BY oldest") == [
        {"city": "Bilbao", "oldest": 19},
        {"city": "Sevilla", "oldest": 34},
        {"city": "Madrid", "oldest": 41},
    ]


def test_order_by_unknown(db):
    with pytest.raises(QueryError):
        db.query("SELECT id FROM people ORDER BY height")


# Rule 7: LIMIT / OFFSET
def test_limit_offset(db):
    assert ids(db.query("SELECT id FROM people ORDER BY id DESC LIMIT 2")) == [6, 5]
    assert ids(db.query("SELECT id FROM people ORDER BY id LIMIT 2 OFFSET 3")) == [4, 5]
    assert ids(db.query("SELECT id FROM people LIMIT 10 OFFSET 5")) == [6]
    assert ids(db.query("SELECT id FROM people LIMIT 0")) == []


# Rule 8: errors
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM nobody",
        "SELECT height FROM people",
        "SELECT id FROM people WHERE",
        "SELECT id FROM people WHERE age >",
        "SELECT id FROM people WHERE (age > 3",
        "SELECT id FROM people WHERE age > 3)",
        "SELECT id FROM people WHERE name = 'Ana",
        "SELECT id FROM people LIMIT",
        "SELECT id FROM people LIMIT 'x'",
        "SELECT id FROM people ORDER age",
        "SELECT id FROM people WHERE id IN ()",
        "SELECT SUM(*) FROM people",
        "SELECT COUNT(height) FROM people",
        "SELECT id, FROM people",
        "SELECT id FROM people extra",
        "",
    ],
)
def test_errors(db, sql):
    with pytest.raises(QueryError):
        db.query(sql)


def test_existing_behaviour(db):
    assert db.query("SELECT * FROM people WHERE id = 2") == [PEOPLE[1]]
    assert db.query("SELECT name FROM people WHERE city = 'Madrid'") == [{"name": "Ana"}, {"name": "Marta"}]
