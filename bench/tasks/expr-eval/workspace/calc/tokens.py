import re
from dataclasses import dataclass

from .errors import CalcError

_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?)|([A-Za-z_]\w*)|(.))")
OPERATORS = set("+-*/%^()")


@dataclass(frozen=True)
class Token:
    kind: str  # "num", "name", "op", "end"
    value: object
    position: int


def tokenize(text: str) -> list[Token]:
    tokens: list[Token] = []
    pos = 0
    while pos < len(text):
        if text[pos:].strip() == "":
            break
        match = _TOKEN.match(text, pos)
        number, name, other = match.groups()
        start = match.start(match.lastindex)
        if number is not None:
            value = float(number) if "." in number else int(number)
            tokens.append(Token("num", value, start))
        elif name is not None:
            tokens.append(Token("name", name, start))
        elif other in OPERATORS:
            tokens.append(Token("op", other, start))
        else:
            raise CalcError(f"unexpected character {other!r}", start)
        pos = match.end()
    tokens.append(Token("end", None, len(text)))
    return tokens
