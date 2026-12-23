import time
from collections import OrderedDict

_MISSING = object()


class LRUCache:
    """A fixed-size cache that evicts the least recently used entry, with an optional TTL."""

    def __init__(self, maxsize: int, ttl: float | None = None, clock=time.monotonic):
        if maxsize <= 0:
            raise ValueError("maxsize must be > 0")
        self.maxsize = maxsize
        self.ttl = ttl
        self.clock = clock
        self._data: OrderedDict = OrderedDict()  # key -> (value, set_at)
        self._hits = 0
        self._misses = 0

    def _purge(self) -> None:
        if self.ttl is None:
            return
        now = self.clock()
        for key in [k for k, (_, at) in self._data.items() if now - at >= self.ttl]:
            del self._data[key]

    def get(self, key, default=None):
        self._purge()
        entry = self._data.get(key, _MISSING)
        if entry is _MISSING:
            self._misses += 1
            return default
        self._hits += 1
        self._data.move_to_end(key)
        return entry[0]

    def set(self, key, value) -> None:
        self._purge()
        if key in self._data:
            self._data.move_to_end(key)
        elif len(self._data) >= self.maxsize:
            self._data.popitem(last=False)
        self._data[key] = (value, self.clock())

    def delete(self, key) -> bool:
        self._purge()
        return self._data.pop(key, _MISSING) is not _MISSING

    def keys(self) -> list:
        """Keys from least to most recently used."""
        self._purge()
        return list(self._data)

    def stats(self) -> dict:
        self._purge()
        return {"hits": self._hits, "misses": self._misses, "size": len(self._data)}

    def __contains__(self, key) -> bool:
        self._purge()
        return key in self._data

    def __len__(self) -> int:
        self._purge()
        return len(self._data)
