from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .fx import to_eur
from .statement import Payment

REFERENCE = re.compile(r"INV-(\d+)", re.IGNORECASE)
TOLERANCE = Decimal("0.01")


@dataclass(frozen=True)
class Invoice:
    number: str  # "INV-1002"
    amount: Decimal  # EUR
    due: date


@dataclass(frozen=True)
class Match:
    payment: Payment
    eur: Decimal
    invoice: Invoice | None  # None = unmatched


def find_reference(description: str) -> str | None:
    found = REFERENCE.search(description)
    return f"INV-{found.group(1)}" if found else None


def match_payments(payments: list[Payment], invoices: list[Invoice], rates: dict[str, Decimal] | None = None) -> list[Match]:
    open_invoices = list(invoices)
    matches = []
    for payment in payments:
        eur = to_eur(payment.amount, payment.currency, rates)
        reference = find_reference(payment.description)
        chosen = None
        if reference:
            for invoice in open_invoices:
                if invoice.number == reference and abs(invoice.amount - eur) <= TOLERANCE:
                    chosen = invoice
                    break
        else:
            candidates = [i for i in open_invoices if i.amount == eur]
            if candidates:
                chosen = min(candidates, key=lambda i: (i.due, i.number))
        if chosen is not None:
            open_invoices.remove(chosen)
        matches.append(Match(payment, eur, chosen))
    return matches
