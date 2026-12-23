`calc/` is a small calculator for formulas in a spreadsheet (tests in `tests/`). Its evaluator reads operators strictly left to right, so `2 + 3 * 4` gives 20. Rewrite the evaluation in `calc/parser.py` so `evaluate(text, variables=None)` follows these rules:

1. Precedence, from lowest to highest: `+ -`, then `* / %`, then unary minus, then `^`. So `-2 ^ 2` is `-4` and `2 * -3` is `-6`.
2. `+ - * / %` are left-associative; `^` is right-associative (`2 ^ 3 ^ 2` is 512).
3. Parentheses group as usual. Names are looked up in `variables`.
4. `/` is true division. When a division gives a whole number it is returned as an `int` (`6 / 3` returns `2`), otherwise as a `float`.
5. Errors raise `CalcError` and never any other exception: division or `%` by zero, an unknown name, unbalanced parentheses, a missing operand (`2 +`, `* 3`), two numbers in a row (`2 3`), and empty input. The error's `position` is the 0-based index in the text of the token where the problem was found: the operator for a division by zero, the name for an unknown name, the `)` for an extra `)`, and `len(text)` for a missing operand or a missing `)` at the end.

Keep `tokenize()` and the public API (`evaluate`, `CalcError`). Add tests for every rule in `tests/`, run `python -m pytest -q` and make sure everything passes.
