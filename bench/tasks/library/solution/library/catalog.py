from datetime import date

from .loans import due_date


class NotAvailable(Exception):
    pass


class Catalog:
    def __init__(self) -> None:
        self._copies: dict[str, int] = {}
        self._loans: list[tuple[str, str, date]] = []  # (isbn, member, due)

    def add_title(self, isbn: str, copies: int = 1) -> None:
        if copies <= 0:
            raise ValueError("copies must be > 0")
        self._copies[isbn] = self._copies.get(isbn, 0) + copies

    def on_loan(self, isbn: str) -> int:
        return sum(1 for loan in self._loans if loan[0] == isbn)

    def is_available(self, isbn: str) -> bool:
        return self.on_loan(isbn) < self._copies.get(isbn, 0)

    def lend(self, isbn: str, member: str, today: date) -> date:
        if not self.is_available(isbn):
            raise NotAvailable(isbn)
        due = due_date(today)
        self._loans.append((isbn, member, due))
        return due

    def give_back(self, isbn: str, member: str) -> None:
        for i, loan in enumerate(self._loans):
            if loan[0] == isbn and loan[1] == member:
                del self._loans[i]
                return
        raise KeyError((isbn, member))
