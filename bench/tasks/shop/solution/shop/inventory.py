class UnknownProduct(KeyError):
    pass


class OutOfStock(Exception):
    pass


class Inventory:
    def __init__(self) -> None:
        self._stock: dict[str, int] = {}

    def add(self, sku: str, quantity: int) -> None:
        if quantity <= 0:
            raise ValueError("quantity must be > 0")
        self._stock[sku] = self._stock.get(sku, 0) + quantity

    def available(self, sku: str) -> int:
        if sku not in self._stock:
            raise UnknownProduct(sku)
        return self._stock[sku]

    def sell(self, sku: str, quantity: int) -> int:
        """Sell `quantity` units and return the remaining stock."""
        if quantity <= 0:
            raise ValueError("quantity must be > 0")
        available = self.available(sku)
        if quantity > available:
            raise OutOfStock(f"{sku}: {quantity} requested, {available} in stock")
        self._stock[sku] = available - quantity
        return self._stock[sku]
