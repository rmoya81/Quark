from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from .errors import ReconError

DATE_FORMATS = {"ACME": ("%m/%d/%Y", "%d/%m/%Y"), "BETA": ("%Y-%m-%d",)}


@dataclass(frozen=True)
class Payment:
    day: date
    description: str
    amount: Decimal
    currency: str


def parse_date(text: str, bank: str) -> date:
    formats = DATE_FORMATS.get(bank)
    if formats is None:
        raise ReconError(f"unknown bank {bank}")
    for fmt in formats:
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    raise ReconError(f"bad date {text!r} for {bank}")


def parse_amount(text: str) -> Decimal:
    try:
        amount = Decimal(text.strip())
    except InvalidOperation:
        raise ReconError(f"bad amount {text!r}") from None
    if amount.as_tuple().exponent < -2:
        raise ReconError(f"too many decimals in {text!r}")
    return amount


def parse_statement(text: str, bank: str) -> list[Payment]:
    payments = []
    for row in csv.reader(io.StringIO(text)):
        if not row or not "".join(row).strip():
            continue
        if len(row) != 4:
            raise ReconError(f"expected 4 fields, got {len(row)}: {row}")
        day, description, amount, currency = row
        payments.append(Payment(parse_date(day, bank), description.strip(), parse_amount(amount), currency.strip().upper()))
    return payments
