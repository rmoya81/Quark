import pytest

from cachekit import LRUCache


def test_set_and_get():
    c = LRUCache(2)
    c.set("a", 1)
    assert c.get("a") == 1
    assert c.get("x", 0) == 0


def test_stats():
    c = LRUCache(2)
    c.set("a", 1)
    c.get("a")
    c.get("b")
    assert c.stats() == {"hits": 1, "misses": 1, "size": 1}


def test_delete():
    c = LRUCache(2)
    c.set("a", 1)
    assert c.delete("a") is True
    assert c.delete("a") is False
    assert len(c) == 0


def test_bad_size():
    with pytest.raises(ValueError):
        LRUCache(0)
