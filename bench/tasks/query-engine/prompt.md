`minisql/` is a tiny SQL-like query engine over in-memory tables, `Database({"table": [row dicts]})` with `db.query(sql)` returning a list of row dicts (tests in `tests/`). So far it only understands `SELECT * | col, ... FROM table [WHERE col = literal]`. Extend it to this grammar (keywords are case-insensitive, table and column names are case-sensitive):

```
SELECT item, ... | *  FROM table  [WHERE condition]  [GROUP BY col, ...]
       [ORDER BY key [ASC|DESC], ...]  [LIMIT n [OFFSET m]]
item:  col | COUNT(*) | COUNT(col) | SUM(col) | AVG(col) | MIN(col) | MAX(col),  each optionally followed by AS alias
```

1. **Result rows** are dicts whose keys follow the select list. A key is the alias if there is one, else the column name, else the aggregate written as `NAME(arg)` with the function name in upper case and no spaces: `sum( price )` gives the key `SUM(price)`, `count(*)` gives `COUNT(*)`.
2. **Conditions**: comparisons `= != <> < <= > >=` between a column and a literal or another column; `col IS NULL`, `col IS NOT NULL`; `col IN (literal, ...)` with at least one value (`IN ()` is a syntax error); `col LIKE 'pattern'`, where `%` matches any run of characters (also none) and `_` exactly one, case-sensitive, against the whole value; `AND`, `OR`, `NOT` and parentheses. `NOT` binds tighter than `AND`, which binds tighter than `OR`. Literals: integers, decimals, `'strings'` (with `''` for a quote) and `NULL`.
3. **NULL** (`None` in a row, or a missing key): a comparison, `IN` or `LIKE` with a NULL value on either side is false, and `NOT` simply flips true and false. So `NOT (age > 30)` is true for a row whose `age` is NULL.
4. **Aggregates** skip NULLs: `COUNT(col)` counts non-NULL values, `COUNT(*)` counts rows. `SUM`, `MIN`, `MAX` and `AVG` of no non-NULL values are `None`, and `COUNT` of nothing is 0. `AVG` always returns a `float`.
5. **Grouping**: with `GROUP BY`, one row per distinct combination of the grouped columns (NULL is a group of its own), in the order each group first appears in the table. Without `GROUP BY`, a select list with any aggregate gives exactly one row, even for an empty table. A plain column in a select list that has aggregates must be in `GROUP BY`; otherwise, and for `*` with `GROUP BY`, it's a `QueryError`.
6. **ORDER BY** keys are a column of the table or a result key (an alias, or an aggregate written as in the select list). `NULL` sorts before every other value in `ASC` (the default) and after them in `DESC`. Ties keep the order they had before sorting. Strings compare as Python strings.
7. **LIMIT n OFFSET m** skips `m` rows (default 0) then keeps at most `n`, after sorting.
8. **Errors** raise `QueryError` and never any other exception: syntax errors, an unknown table, an unknown column (a column is known if at least one row of the table has that key; in an empty table every column is accepted), and the misuses in rule 5.

Keep `Database`, `QueryError` and `tokenize`. Add tests for every rule in `tests/`, run `python -m pytest -q` and make sure everything passes.
