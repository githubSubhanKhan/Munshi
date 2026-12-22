"""A sellable menu row as the rest of the app sees it, independent of where the menu is stored."""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict

CURRENCY = "Rs"


def format_price(amount: Decimal) -> str:
    """A price as customers see it: Rs 450, Rs 1,100, or Rs 99.50 when it has paisa."""
    if amount == amount.to_integral_value():
        return f"{CURRENCY} {int(amount):,}"
    return f"{CURRENCY} {amount:,.2f}"


class MenuItem(BaseModel):
    """One sellable variant of a dish, for example Chicken Biryani (Half).

    A dish sold in several sizes or flavours has one MenuItem per variant, since each has its own
    price and its own stock.
    """

    # Menu data is cached and shared between requests, so nothing may change it in place.
    model_config = ConfigDict(frozen=True)

    # Unique per row. Orders and stock updates refer to a row by this id.
    item_id: str
    name: str
    # None for a dish sold in a single form.
    variant: str | None = None
    category: str = ""
    # In the restaurant's currency.
    price: Decimal
    stock_quantity: int
    # Switched off by the restaurant when it is not serving the item, whatever the stock says.
    available: bool
    # Marked by the restaurant as one of its special dishes, for customers who ask what is special.
    special: bool = False
    # The restaurant's own note about the dish: spice level, ingredients, how many it serves.
    description: str = ""

    @property
    def display_name(self) -> str:
        return f"{self.name} ({self.variant})" if self.variant else self.name

    @property
    def can_be_ordered(self) -> bool:
        return self.available and self.stock_quantity > 0
