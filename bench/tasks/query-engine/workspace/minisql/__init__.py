"""A tiny SQL-like query engine over in-memory tables (lists of dicts)."""

from .engine import Database
from .errors import QueryError

__all__ = ["Database", "QueryError"]
