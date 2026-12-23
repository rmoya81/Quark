from .storage import Store


def resolve_links(store: Store, key: str) -> list[str]:
    """Titles of the notes `key` links to; broken links are shown as '(missing: k)'."""
    note = store.get_item(key)
    titles = []
    for target in note.links:
        try:
            titles.append(store.get_item(target).title)
        except KeyError:
            titles.append(f"(missing: {target})")
    return titles


def backlinks(store: Store, key: str) -> list[str]:
    """Keys of the notes that link to `key`."""
    return [k for k in store.keys() if key in store.get_item(k).links]
