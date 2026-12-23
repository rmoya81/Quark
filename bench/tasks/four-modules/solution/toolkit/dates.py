from datetime import date


def parse_iso_week(text: str) -> date:
    """'2026-W10' -> the Monday of that ISO week."""
    year_text, week_text = text.split("-W")
    return date.fromisocalendar(int(year_text), int(week_text), 1)
