from __future__ import annotations

import re
from dataclasses import dataclass, field

from .errors import QueryError
from .lexer import Token, tokenize

AGGREGATES = {"COUNT", "SUM", "AVG", "MIN", "MAX"}
COMPARISONS = {"=", "!=", "<", "<=", ">", ">="}
NULL = object()  # the NULL literal


@dataclass
class Item:
    key: str
    column: str | None = None  # a plain column
    function: str | None = None  # an aggregate
    argument: str | None = None  # its column, or "*"


@dataclass
class Query:
    table: str
    items: list[Item] | None  # None = *
    where: tuple | None = None
    group: list[str] = field(default_factory=list)
    order: list[tuple[str, bool]] = field(default_factory=list)  # (key, descending)
    limit: int | None = None
    offset: int = 0


class Parser:
    def __init__(self, text: str):
        self.tokens = tokenize(text)
        self.pos = 0

    def peek(self, offset: int = 0) -> Token:
        return self.tokens[min(self.pos + offset, len(self.tokens) - 1)]

    def at(self, kind: str, value=None) -> bool:
        token = self.peek()
        return token.kind == kind and (value is None or token.value == value)

    def take(self, kind: str, value=None) -> Token:
        token = self.peek()
        if not self.at(kind, value):
            raise QueryError(f"expected {value or kind} at {token.pos}")
        self.pos += 1
        return token

    def accept(self, kind: str, value=None) -> bool:
        if self.at(kind, value):
            self.pos += 1
            return True
        return False

    def parse(self) -> Query:
        self.take("keyword", "SELECT")
        items = None if self.accept("symbol", "*") else self.items()
        self.take("keyword", "FROM")
        query = Query(table=self.take("name").value, items=items)
        if self.accept("keyword", "WHERE"):
            query.where = self.or_expr()
        if self.accept("keyword", "GROUP"):
            self.take("keyword", "BY")
            query.group = [self.take("name").value]
            while self.accept("symbol", ","):
                query.group.append(self.take("name").value)
        if self.accept("keyword", "ORDER"):
            self.take("keyword", "BY")
            query.order = [self.order_key()]
            while self.accept("symbol", ","):
                query.order.append(self.order_key())
        if self.accept("keyword", "LIMIT"):
            query.limit = self.count()
            if self.accept("keyword", "OFFSET"):
                query.offset = self.count()
        self.take("end")
        return query

    def count(self) -> int:
        token = self.take("number")
        if not isinstance(token.value, int):
            raise QueryError(f"expected a whole number at {token.pos}")
        return token.value

    def aggregate(self) -> tuple[str, str] | None:
        """FUNC(arg) if one starts here, as (FUNC, arg)."""
        token = self.peek()
        if token.kind == "name" and token.value.upper() in AGGREGATES and self.peek(1).kind == "symbol" and self.peek(1).value == "(":
            function = token.value.upper()
            self.pos += 2
            if self.accept("symbol", "*"):
                if function != "COUNT":
                    raise QueryError(f"{function}(*) is not allowed")
                argument = "*"
            else:
                argument = self.take("name").value
            self.take("symbol", ")")
            return function, argument
        return None

    def items(self) -> list[Item]:
        items = [self.item()]
        while self.accept("symbol", ","):
            items.append(self.item())
        return items

    def item(self) -> Item:
        aggregate = self.aggregate()
        if aggregate:
            item = Item(key=f"{aggregate[0]}({aggregate[1]})", function=aggregate[0], argument=aggregate[1])
        else:
            name = self.take("name").value
            item = Item(key=name, column=name)
        if self.accept("keyword", "AS"):
            item.key = self.take("name").value
        return item

    def order_key(self) -> tuple[str, bool]:
        aggregate = self.aggregate()
        key = f"{aggregate[0]}({aggregate[1]})" if aggregate else self.take("name").value
        descending = False
        if self.accept("keyword", "DESC"):
            descending = True
        else:
            self.accept("keyword", "ASC")
        return key, descending

    # conditions: ("or", a, b) ("and", a, b) ("not", a) ("cmp", op, left, right) ("null", col, negated)
    # ("in", col, values) ("like", col, pattern); operands are ("col", name) or ("lit", value)
    def or_expr(self) -> tuple:
        left = self.and_expr()
        while self.accept("keyword", "OR"):
            left = ("or", left, self.and_expr())
        return left

    def and_expr(self) -> tuple:
        left = self.not_expr()
        while self.accept("keyword", "AND"):
            left = ("and", left, self.not_expr())
        return left

    def not_expr(self) -> tuple:
        if self.accept("keyword", "NOT"):
            return ("not", self.not_expr())
        return self.primary()

    def primary(self) -> tuple:
        if self.accept("symbol", "("):
            inner = self.or_expr()
            self.take("symbol", ")")
            return inner
        left = self.operand()
        if self.accept("keyword", "IS"):
            negated = self.accept("keyword", "NOT")
            self.take("keyword", "NULL")
            return ("null", left, negated)
        if self.accept("keyword", "IN"):
            self.take("symbol", "(")
            values = [self.literal()]
            while self.accept("symbol", ","):
                values.append(self.literal())
            self.take("symbol", ")")
            return ("in", left, values)
        if self.accept("keyword", "LIKE"):
            return ("like", left, self.take("string").value)
        token = self.peek()
        if token.kind == "symbol" and token.value in COMPARISONS:
            self.pos += 1
            return ("cmp", token.value, left, self.operand())
        raise QueryError(f"expected a comparison at {token.pos}")

    def operand(self) -> tuple:
        if self.at("name"):
            return ("col", self.take("name").value)
        return ("lit", self.literal())

    def literal(self):
        token = self.peek()
        if token.kind in ("number", "string"):
            self.pos += 1
            return token.value
        if self.accept("keyword", "NULL"):
            return None
        raise QueryError(f"expected a value at {token.pos}")


def like_regex(pattern: str) -> re.Pattern:
    parts = ["." if ch == "_" else ".*" if ch == "%" else re.escape(ch) for ch in pattern]
    return re.compile("".join(parts), re.DOTALL)


class Database:
    def __init__(self, tables: dict[str, list[dict]] | None = None):
        self.tables: dict[str, list[dict]] = {name: [dict(r) for r in rows] for name, rows in (tables or {}).items()}

    def query(self, sql: str) -> list[dict]:
        """Run a SELECT and return its rows as dicts (keys in select-list order)."""
        try:
            return self._run(Parser(sql).parse())
        except QueryError:
            raise
        except (TypeError, ValueError, KeyError, IndexError, re.error) as exc:
            raise QueryError(str(exc)) from exc

    def _run(self, q: Query) -> list[dict]:
        if q.table not in self.tables:
            raise QueryError(f"no table {q.table}")
        rows = self.tables[q.table]
        known: set[str] = set()
        for row in rows:
            known.update(row)

        def check(column: str) -> None:
            if rows and column not in known:
                raise QueryError(f"no column {column}")

        for item in q.items or []:
            if item.column:
                check(item.column)
            elif item.argument != "*":
                check(item.argument)
        for column in q.group:
            check(column)
        if q.where:
            self._check_condition(q.where, check)

        rows = [r for r in rows if q.where is None or self._test(q.where, r)]
        has_aggregates = any(item.function for item in q.items or [])
        result_keys = {item.key for item in q.items or []}

        if q.items is None:
            if q.group:
                raise QueryError("SELECT * can't be used with GROUP BY")
            columns = list(rows[0]) if rows else []
            pairs = [({c: r.get(c) for c in (columns or list(r))}, r) for r in rows]
        elif q.group or has_aggregates:
            for item in q.items:
                if item.column and item.column not in q.group:
                    raise QueryError(f"{item.column} must be in GROUP BY")
            groups: dict[tuple, list[dict]] = {}
            for row in rows:
                groups.setdefault(tuple(row.get(c) for c in q.group), []).append(row)
            if not q.group:
                groups = {(): rows}
            pairs = []
            for members in groups.values():
                out = {item.key: (members[0].get(item.column) if item.column else aggregate(item, members)) for item in q.items}
                pairs.append((out, members[0] if members else {}))
        else:
            pairs = [({item.key: r.get(item.column) for item in q.items}, r) for r in rows]

        for key, _ in q.order:
            if key not in result_keys and self.tables[q.table] and key not in known:
                raise QueryError(f"no column {key}")
        # Sort by the last key first: Python's sort is stable, so earlier keys win and ties
        # keep the order they had.
        for key, descending in reversed(q.order):

            def value(pair, key=key):
                out, source = pair
                return out[key] if key in out else source.get(key)

            present = [p for p in pairs if value(p) is not None]
            missing = [p for p in pairs if value(p) is None]
            present.sort(key=value, reverse=descending)  # reverse=True keeps ties in order too
            pairs = present + missing if descending else missing + present

        out = [p[0] for p in pairs]
        out = out[q.offset :]
        if q.limit is not None:
            out = out[: q.limit]
        return out

    def _check_condition(self, node: tuple, check) -> None:
        kind = node[0]
        if kind in ("and", "or"):
            self._check_condition(node[1], check)
            self._check_condition(node[2], check)
        elif kind == "not":
            self._check_condition(node[1], check)
        else:
            operands = node[2:4] if kind == "cmp" else node[1:2]
            for operand in operands:
                if operand[0] == "col":
                    check(operand[1])

    def _test(self, node: tuple, row: dict) -> bool:
        kind = node[0]
        if kind == "or":
            return self._test(node[1], row) or self._test(node[2], row)
        if kind == "and":
            return self._test(node[1], row) and self._test(node[2], row)
        if kind == "not":
            return not self._test(node[1], row)
        if kind == "null":
            is_null = operand(node[1], row) is None
            return not is_null if node[2] else is_null
        if kind == "in":
            value = operand(node[1], row)
            return value is not None and any(v is not None and v == value for v in node[2])
        if kind == "like":
            value = operand(node[1], row)
            return isinstance(value, str) and like_regex(node[2]).fullmatch(value) is not None
        op, left, right = node[1], operand(node[2], row), operand(node[3], row)
        if left is None or right is None:
            return False
        if op == "=":
            return left == right
        if op == "!=":
            return left != right
        if op == "<":
            return left < right
        if op == "<=":
            return left <= right
        if op == ">":
            return left > right
        return left >= right


def operand(node: tuple, row: dict):
    return row.get(node[1]) if node[0] == "col" else node[1]


def aggregate(item: Item, rows: list[dict]):
    if item.argument == "*":
        return len(rows)
    values = [r.get(item.argument) for r in rows if r.get(item.argument) is not None]
    if item.function == "COUNT":
        return len(values)
    if not values:
        return None
    if item.function == "SUM":
        return sum(values)
    if item.function == "AVG":
        return float(sum(values)) / len(values)
    return min(values) if item.function == "MIN" else max(values)
