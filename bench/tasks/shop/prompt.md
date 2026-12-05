This is a small Python shop package (`shop/`, tests in `tests/`). Two bugs were reported:

1. Combining coupons whose percentages add up to more than 100% produces a negative price. A price must never go below 0.
2. `Inventory.sell()` lets you sell more units than are in stock, leaving a negative stock count. It must raise `OutOfStock` instead and leave the stock unchanged.

Fix both bugs and add tests in `tests/` that cover them. Run the test suite with `python -m pytest -q` and make sure everything passes.
