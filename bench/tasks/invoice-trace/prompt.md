`billing/` builds customer invoices (tests in `tests/`, rules in `docs/BILLING.md`). Customers report two problems:

- Some invoice totals are one cent off.
- With a discount code, they pay tax on the price before the discount.

Find the causes (there may be more than one, in different files) and fix them so invoices follow `docs/BILLING.md` exactly. Add regression tests in `tests/` for every cause you find. Run `python -m pytest -q` and make sure everything passes.
