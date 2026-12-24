from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .matching import Match


@dataclass(frozen=True)
class Summary:
    total_eur: Decimal
    matched: int
    unmatched: list[Match]


def summarize(matches: list[Match]) -> Summary:
    total = sum((m.eur for m in matches), Decimal("0"))
    return Summary(total_eur=total, matched=sum(1 for m in matches if m.invoice), unmatched=[m for m in matches if m.invoice is None])
