from .errors import CalcError
from .tokens import Token, tokenize

# Binary operators: precedence and right-associativity. Unary minus sits between * and ^.
_BINARY = {"+": (1, False), "-": (1, False), "*": (2, False), "/": (2, False), "%": (2, False), "^": (4, True)}
_UNARY = 3


def _normalize(value):
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _apply(op: Token, left, right):
    if op.value in "/%" and right == 0:
        raise CalcError("division by zero", op.position)
    if op.value == "+":
        return left + right
    if op.value == "-":
        return left - right
    if op.value == "*":
        return left * right
    if op.value == "/":
        return left / right
    if op.value == "%":
        return left % right
    return left**right


class _Parser:
    def __init__(self, text: str, variables: dict):
        self.tokens = tokenize(text)
        self.i = 0
        self.variables = variables

    def peek(self) -> Token:
        return self.tokens[self.i]

    def take(self) -> Token:
        token = self.tokens[self.i]
        self.i += 1
        return token

    def expression(self, min_prec: int = 0):
        left = self.unary()
        while True:
            token = self.peek()
            if token.kind != "op" or token.value not in _BINARY:
                return left
            prec, right_assoc = _BINARY[token.value]
            if prec < min_prec:
                return left
            self.take()
            right = self.expression(prec if right_assoc else prec + 1)
            left = _apply(token, left, right)

    def unary(self):
        token = self.peek()
        if token.kind == "op" and token.value == "-":
            self.take()
            return -self.expression(_UNARY)
        return self.primary()

    def primary(self):
        token = self.take()
        if token.kind == "num":
            return token.value
        if token.kind == "name":
            if token.value not in self.variables:
                raise CalcError(f"unknown name {token.value}", token.position)
            return self.variables[token.value]
        if token.kind == "op" and token.value == "(":
            value = self.expression()
            closing = self.take()
            if not (closing.kind == "op" and closing.value == ")"):
                raise CalcError("missing )", closing.position)
            return value
        raise CalcError("missing operand", token.position)


def evaluate(text: str, variables: dict | None = None):
    """Evaluate a formula with the usual precedence rules."""
    parser = _Parser(text, variables or {})
    value = parser.expression()
    rest = parser.peek()
    if rest.kind != "end":
        raise CalcError("unexpected " + (")" if rest.value == ")" else "token"), rest.position)
    return _normalize(value)
