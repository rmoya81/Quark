`toolkit/` has four independent modules, each with one reported bug:

- `toolkit/discounts.py`: `bulk_price()` should give 10% off from 10 units and 20% off from 50 units, but orders of exactly 10 or exactly 50 units get the lower discount.
- `toolkit/dates.py`: `parse_iso_week()` returns the wrong Monday for ISO weeks of years that start on Friday, Saturday or Sunday (e.g. 2027-W01 is Monday 2027-01-04).
- `toolkit/validation.py`: `is_valid_email()` accepts addresses with an empty local part (`@example.com`) or with two `@` signs.
- `toolkit/stats.py`: `median()` returns the wrong value for lists with an even number of items and fails on unsorted input.

The four fixes don't depend on each other. Delegate each one to its own subagent so they run in parallel; each subagent fixes its module and adds tests for it in `tests/`. When they are done, check the merged result, run `python -m pytest -q` and make sure everything passes, then write a short `SUMMARY.md` listing what was fixed.
