import pytest

from calc import CalcError, evaluate


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2 + 3 * 4", 14),
        ("(2 + 3) * 4", 20),
        ("10 - 4 - 3", 3),
        ("100 / 10 / 5", 2),
        ("2 ^ 3 ^ 2", 512),
        ("-2 ^ 2", -4),
        ("2 * -3", -6),
        ("--3", 3),
        ("7 % 4 * 2", 6),
        ("(1 + 2) * (3 + 4) ^ 2", 147),
        ("1.5 * 4", 6),
        ("7 / 2", 3.5),
        ("-(2 + 3) * 2", -10),
    ],
)
def test_values(text, expected):
    result = evaluate(text)
    assert result == expected
    if "/" in text:
        # Rule 4 is about division: a whole quotient is an int, otherwise a float.
        assert type(result) is type(expected)


def test_whole_division_results_are_int():
    assert type(evaluate("6 / 3")) is int
    assert type(evaluate("100 / 10 / 5")) is int
    assert type(evaluate("7 / 2")) is float


def test_variables():
    assert evaluate("rate * (base + 2)", {"rate": 3, "base": 4}) == 18


# Positions the prompt's wording leaves open, also accepted: the divisor's start for a division
# by zero, the unmatched "(" for a parenthesis never closed, and len(text) for a missing operand
# at the start ("`len(text)` for a missing operand or a missing `)` at the end" reads both ways).
ALSO_ACCEPTED = {"1 / 0": 4, "5 % (2 - 2)": 4, "(1 + 2": 0, "* 3": 3}


@pytest.mark.parametrize(
    "text, position",
    [
        ("1 / 0", 2),
        ("5 % (2 - 2)", 2),
        ("x + 1", 0),
        ("(1 + 2", 6),
        ("1 + 2)", 5),
        ("2 +", 3),
        ("* 3", 0),
        ("2 3", 2),
        ("", 0),
        ("   ", 3),
    ],
)
def test_errors(text, position):
    with pytest.raises(CalcError) as info:
        evaluate(text)
    accepted = {position}
    if text in ALSO_ACCEPTED:
        accepted.add(ALSO_ACCEPTED[text])
    assert info.value.position in accepted
