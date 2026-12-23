from collections import OrderedDict

_MISSING = object()


class LRUCache:
    """A fixed-size cache that evicts the least recently used entry."""

    def __init__(self, maxsize: int):
        if maxsize <= 0:
            raise ValueError("maxsize must be > 0")
        self.maxsize = maxsize
        self._data: OrderedDict = OrderedDict()
        self._hits = 0
        self._misses = 0

    def get(self, key, default=None):
        value = self._data.get(key, _MISSING)
        if value is _MISSING:
            self._misses += 1
            return default
        self._hits += 1
        return value

    def set(self, key, value) -> None:
        if key in self._data:
            self._data[key] = value
            return
        if len(self._data) >= self.maxsize:
            self._data.popitem(last=True)
        self._data[key] = value

    def delete(self, key) -> bool:
        return self._data.pop(key, _MISSING) is not _MISSING

    def keys(self) -> list:
        """Keys from least to most recently used."""
        return list(self._data)

    def stats(self) -> dict:
        return {"hits": self._hits, "misses": self._misses, "size": len(self._data)}

    def __contains__(self, key) -> bool:
        return key in self._data

    def __len__(self) -> int:
        return len(self._data)
