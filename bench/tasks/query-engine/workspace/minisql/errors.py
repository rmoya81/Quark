class QueryError(Exception):
    """Any problem with a query: syntax, unknown table or column, misuse of aggregates."""
