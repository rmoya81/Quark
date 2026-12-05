This is a small Python library-loans package (`library/`, tests in `tests/`). Two bugs were reported:

1. The due date of a loan is wrong. A loan lasts `LOAN_DAYS` calendar days counted from the loan date, and if that day falls on a Sunday (the library is closed) it moves to the following Monday. Right now loans that cross the end of a month get a wrong date and Sundays are not handled.
2. `Catalog.is_available()` says a title is available as soon as it is in the catalog, even when every copy is already on loan. A title is available only while at least one copy is not on loan.

Fix both bugs and add tests in `tests/` that cover them. Run the test suite with `python -m pytest -q` and make sure everything passes.
