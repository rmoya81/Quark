from collections import Counter

from .storage import Store


def tag_counts(store: Store) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for key in store.keys():
        counts.update(store.fetch(key).tags)
    return dict(counts)


def add_tag(store: Store, key: str, tag: str) -> bool:
    """Add a tag; returns False if the note doesn't exist."""
    note = store.fetch(key)
    if note is None:
        return False
    if tag not in note.tags:
        note.tags.append(tag)
    return True
