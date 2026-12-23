from .storage import Store


def search(store: Store, words: str) -> list[str]:
    """Keys of the notes whose title or body contains every word (case-insensitive)."""
    wanted = words.lower().split()
    found = []
    for key in store.keys():
        note = store.get_item(key)
        text = f"{note.title} {note.body}".lower()
        if all(word in text for word in wanted):
            found.append(key)
    return found
