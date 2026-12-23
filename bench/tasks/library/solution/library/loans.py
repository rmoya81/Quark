from datetime import date, timedelta

LOAN_DAYS = 21


def due_date(loan_date: date) -> date:
    """Return the day the book must be back (Sundays move to Monday)."""
    due = loan_date + timedelta(days=LOAN_DAYS)
    if due.weekday() == 6:
        due += timedelta(days=1)
    return due
