from __future__ import annotations

from .errors import QueryError
from .lexer import Token, tokenize


class Database:
    def __init__(self, tables: dict[str, list[dict]] | None = None):
        self.tables: dict[str, list[dict]] = {name: [dict(r) for r in rows] for name, rows in (tables or {}).items()}

    def query(self, sql: str) -> list[dict]:
        """Run a SELECT and return its rows as dicts (keys in select-list order)."""
        tokens = tokenize(sql)
        pos = 0

        def peek() -> Token:
            return tokens[pos]

        def take(kind: str, value=None) -> Token:
            nonlocal pos
            token = tokens[pos]
            if token.kind != kind or (value is not None and token.value != value):
                raise QueryError(f"expected {value or kind} at {token.pos}")
            pos += 1
            return token

        take("keyword", "SELECT")
        columns: list[str] | None
        if peek().kind == "symbol" and peek().value == "*":
            take("symbol", "*")
            columns = None
        else:
            columns = [take("name").value]
            while peek().kind == "symbol" and peek().value == ",":
                take("symbol", ",")
                columns.append(take("name").value)
        take("keyword", "FROM")
        table = take("name").value
        if table not in self.tables:
            raise QueryError(f"no table {table}")
        rows = self.tables[table]

        if peek().kind == "keyword" and peek().value == "WHERE":
            # Only `column = literal` for now.
            take("keyword", "WHERE")
            column = take("name").value
            take("symbol", "=")
            literal = peek()
            if literal.kind not in ("number", "string"):
                raise QueryError(f"expected a value at {literal.pos}")
            pos += 1
            rows = [r for r in rows if r.get(column) == literal.value]
        take("end")

        names = columns or (list(rows[0]) if rows else [])
        for name in names:
            if rows and name not in rows[0]:
                raise QueryError(f"no column {name}")
        return [{name: row.get(name) for name in names} for row in rows]
