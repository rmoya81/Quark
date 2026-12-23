from cachekit import LRUCache


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_evicts_least_recently_used():
    c = LRUCache(2)
    c.set("a", 1)
    c.set("b", 2)
    c.set("c", 3)
    assert "a" not in c
    assert c.keys() == ["b", "c"]


def test_get_and_update_refresh_recency():
    c = LRUCache(2)
    c.set("a", 1)
    c.set("b", 2)
    assert c.get("a") == 1
    c.set("c", 3)
    assert c.keys() == ["a", "c"]
    c.set("a", 10)
    c.set("d", 4)
    assert c.keys() == ["a", "d"]
    assert c.get("a") == 10


def test_contains_and_len_do_not_refresh():
    c = LRUCache(2)
    c.set("a", 1)
    c.set("b", 2)
    assert "a" in c and len(c) == 2
    c.set("c", 3)
    assert c.keys() == ["b", "c"]


def test_ttl_expiry():
    clock = Clock()
    c = LRUCache(3, ttl=10, clock=clock)
    c.set("a", 1)
    clock.now += 5
    c.set("b", 2)
    assert c.get("a") == 1  # reading doesn't extend the ttl
    clock.now += 5
    assert c.get("a") is None
    assert "a" not in c
    assert len(c) == 1 and c.keys() == ["b"]
    clock.now += 5
    assert len(c) == 0 and c.keys() == []
    assert c.stats()["misses"] == 1 and c.stats()["hits"] == 1


def test_set_restarts_ttl():
    clock = Clock()
    c = LRUCache(2, ttl=10, clock=clock)
    c.set("a", 1)
    clock.now += 8
    c.set("a", 2)
    clock.now += 8
    assert c.get("a") == 2


def test_expired_entries_never_evict_live_ones():
    clock = Clock()
    c = LRUCache(2, ttl=10, clock=clock)
    c.set("old", 1)
    clock.now += 3
    c.set("live", 2)
    clock.now += 8  # "old" expired, "live" not
    c.set("new", 3)
    assert c.keys() == ["live", "new"]
    assert c.get("live") == 2


def test_no_ttl_never_expires():
    clock = Clock()
    c = LRUCache(1, clock=clock)
    c.set("a", 1)
    clock.now += 10**9
    assert c.get("a") == 1
