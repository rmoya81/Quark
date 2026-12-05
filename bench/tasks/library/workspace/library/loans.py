from datetime import date

LOAN_DAYS = 21


def due_date(loan_date: date) -> date:
    """Return the day the book must be back."""
    return loan_date.replace(day=min(loan_date.day + LOAN_DAYS, 28))
