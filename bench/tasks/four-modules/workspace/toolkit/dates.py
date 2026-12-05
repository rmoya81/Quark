from datetime import date, timedelta


def parse_iso_week(text: str) -> date:
    """'2026-W10' -> the Monday of that ISO week."""
    year_text, week_text = text.split("-W")
    year, week = int(year_text), int(week_text)
    jan1 = date(year, 1, 1)
    first_monday = jan1 - timedelta(days=jan1.weekday())
    return first_monday + timedelta(weeks=week - 1)
