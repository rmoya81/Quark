from .model import Note


class Store:
    """In-memory note storage."""

    def __init__(self) -> None:
        self._notes: dict[str, Note] = {}

    def put(self, note: Note) -> None:
        self._notes[note.key] = note

    def get_item(self, key: str) -> Note:
        return self._notes[key]

    def delete(self, key: str) -> None:
        del self._notes[key]

    def keys(self) -> list[str]:
        return sorted(self._notes)
