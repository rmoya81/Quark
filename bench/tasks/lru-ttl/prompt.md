`cachekit/` has an in-memory LRU cache (tests in `tests/`). Two bugs were reported and one feature is wanted:

1. When the cache is full, adding a new key evicts the wrong entry: it must evict the **least recently used** one.
2. Reading a key with `get()` doesn't count as using it, so a key that is read all the time can still be evicted. A successful `get()` and a `set()` of an existing key both make the key the most recently used; `in` and `len()` don't.
3. New: `LRUCache(maxsize, ttl=None, clock=time.monotonic)`. With a `ttl` (seconds), an entry expires `ttl` seconds after it was last **set** (reading doesn't extend it). An expired entry behaves exactly like a missing one for `get()`, `in`, `len()` and `keys()`, and never causes another entry to be evicted. `clock` is a function returning the current time, so tests can control it. `ttl=None` means entries never expire, and every existing call must keep working.

Keep the public API (`get`, `set`, `delete`, `keys`, `in`, `len`, `stats`) and make `stats()` keep counting hits and misses (an expired entry counts as a miss). Add tests for each point in `tests/` (use a fake clock, not `sleep`), run `python -m pytest -q` and make sure everything passes.
