from .storage import Store


def to_markdown(store: Store, key: str) -> str:
    note = store.fetch(key)
    if note is None:
        raise KeyError(key)  # as before the migration
    lines = [f"# {note.title}", ""]
    if note.body:
        lines += [note.body, ""]
    if note.tags:
        lines.append("Tags: " + ", ".join(f"#{t}" for t in note.tags))
    return "\n".join(lines).rstrip() + "\n"


def export_all(store: Store) -> str:
    return "\n".join(to_markdown(store, key) for key in store.keys())


def title_or_none(store: Store, key: str) -> str | None:
    note = store.fetch(key)
    return note.title if note is not None else None
