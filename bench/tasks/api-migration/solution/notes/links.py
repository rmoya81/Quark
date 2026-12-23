from .storage import Store


def resolve_links(store: Store, key: str) -> list[str]:
    """Titles of the notes `key` links to; broken links are shown as '(missing: k)'."""
    note = store.fetch(key)
    if note is None:
        raise KeyError(key)  # as before the migration
    titles = []
    for target in note.links:
        linked = store.fetch(target)
        titles.append(linked.title if linked is not None else f"(missing: {target})")
    return titles


def backlinks(store: Store, key: str) -> list[str]:
    """Keys of the notes that link to `key`."""
    return [k for k in store.keys() if key in store.fetch(k).links]
