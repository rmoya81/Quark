`notes/` is a small note-taking package (tests in `tests/`). We are changing its storage API:

- `Store.get_item(key)` becomes `Store.fetch(key, default=None)`. `fetch` returns `default` when the key is missing instead of raising `KeyError`.
- Update **every** caller in `notes/` and in `tests/` to use `fetch`. Where a caller catches `KeyError` from `get_item`, use the default instead of the `try`/`except`.
- Third-party code still calls `get_item`, so keep it working exactly as before (it still raises `KeyError` for a missing key), but make it emit a `DeprecationWarning` that names `fetch`.
- Nothing else in the behaviour of the package may change.

Run `python -m pytest -q` and make sure everything passes.
