`recon/` matches bank statement payments to our open invoices; the rules are in `docs/RECON.md` and the tests in `tests/`. The finance team reports:

- Some ACME payments made early in the month show up on the wrong date.
- Some converted amounts are one cent off.
- Two payments were matched to the same invoice.
- Some payments stay unmatched although `docs/RECON.md` says they should match.

Find every cause (there may be several, in different files) and fix them so the code follows `docs/RECON.md` exactly. Keep the public API (`recon/__init__.py`). Add a regression test in `tests/` for every cause you find, run `python -m pytest -q` and make sure everything passes.
