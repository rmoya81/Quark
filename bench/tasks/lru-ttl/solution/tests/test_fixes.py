from cachekit import LRUCache


def test_lru_and_ttl():
    now = [0.0]
    c = LRUCache(2, ttl=5, clock=lambda: now[0])
    c.set("a", 1)
    c.set("b", 2)
    c.get("a")
    c.set("c", 3)
    assert c.keys() == ["a", "c"]
    now[0] = 6
    assert c.get("a") is None
