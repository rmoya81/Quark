from .errors import CalcError
from .tokens import tokenize


def _apply(op, left, right, position):
    if op == "+":
        return left + right
    if op == "-":
        return left - right
    if op == "*":
        return left * right
    if op == "/":
        return left / right
    if op == "%":
        return left % right
    if op == "^":
        return left ** right
    raise CalcError(f"unknown operator {op}", position)


def evaluate(text: str, variables: dict | None = None):
    """Evaluate a formula, reading operators from left to right."""
    variables = variables or {}
    tokens = [t for t in tokenize(text) if t.kind != "end" and t.value not in ("(", ")")]
    result = None
    op = None
    for token in tokens:
        if token.kind == "num":
            value = token.value
        elif token.kind == "name":
            value = variables[token.value]
        else:
            op = token
            continue
        result = value if result is None else _apply(op.value, result, value, op.position)
    return result
