from calc import evaluate, tokenize


def test_single_number():
    assert evaluate("42") == 42


def test_addition():
    assert evaluate("1 + 2 + 3") == 6


def test_tokenize_positions():
    tokens = tokenize("12 + x")
    assert [(t.kind, t.value, t.position) for t in tokens] == [
        ("num", 12, 0),
        ("op", "+", 3),
        ("name", "x", 5),
        ("end", None, 6),
    ]
