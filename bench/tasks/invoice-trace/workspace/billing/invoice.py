from dataclasses import dataclass, field

from .discounts import discount_for, discount_percent
from .money import parse_price
from .tax import RATES, tax_for
from .errors import BillingError


@dataclass
class Line:
    description: str
    unit_cents: int
    quantity: int
    category: str

    @property
    def net(self) -> int:
        return self.unit_cents * self.quantity


@dataclass
class Invoice:
    lines: list[Line] = field(default_factory=list)
    code: str | None = None

    def add_line(self, description: str, price: str, quantity: int = 1, category: str = "standard") -> None:
        if quantity <= 0:
            raise BillingError("quantity must be > 0")
        if category not in RATES:
            raise BillingError(f"unknown category: {category}")
        self.lines.append(Line(description, parse_price(price), quantity, category))

    def apply_code(self, code: str) -> None:
        discount_percent(code)  # validates
        self.code = code

    def line_totals(self) -> list[int]:
        totals = []
        for line in self.lines:
            gross = line.net + tax_for(line.net, line.category)
            totals.append(gross - discount_for(gross, self.code))
        return totals

    def total(self) -> int:
        return sum(self.line_totals())
