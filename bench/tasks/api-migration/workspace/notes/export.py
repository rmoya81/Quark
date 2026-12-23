from .storage import Store


def to_markdown(store: Store, key: str) -> str:
    note = store.get_item(key)
    lines = [f"# {note.title}", ""]
    if note.body:
        lines += [note.body, ""]
    if note.tags:
        lines.append("Tags: " + ", ".join(f"#{t}" for t in note.tags))
    return "\n".join(lines).rstrip() + "\n"


def export_all(store: Store) -> str:
    return "\n".join(to_markdown(store, key) for key in store.keys())


def title_or_none(store: Store, key: str) -> str | None:
    try:
        return store.get_item(key).title
    except KeyError:
        return None
