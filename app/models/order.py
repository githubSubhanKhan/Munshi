"""Orders: what the order extractor read from a customer message, and the order built from it."""

from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from app.models.menu import MenuItem


class OrderAction(StrEnum):
    # Add this many of the item to the order.
    ADD = "add"
    # Change the item already in the order to this quantity. 0 removes it.
    SET = "set"


class ExtractedLineStatus(StrEnum):
    # Exactly one menu row fits.
    MATCHED = "matched"
    # Several menu rows fit and the customer did not say which, for example "biryani" when there are
    # chicken and beef biryani in half and full.
    AMBIGUOUS = "ambiguous"
    # Nothing on the menu fits.
    NOT_ON_MENU = "not_on_menu"
    # The extractor cannot tell what item is meant.
    UNCLEAR = "unclear"


class ExtractedLine(BaseModel):
    """One item the customer asked for, as the extractor read it."""

    model_config = ConfigDict(frozen=True)

    # The customer's own words for this item, quoted back when something needs fixing.
    customer_words: str
    action: OrderAction = OrderAction.ADD
    quantity: int
    status: ExtractedLineStatus
    # For MATCHED only: the menu row, as its item_id appears in the menu.
    item_id: str | None = None
    # For AMBIGUOUS only: every menu row the customer may have meant.
    option_ids: tuple[str, ...] = ()


class ExtractedOrder(BaseModel):
    model_config = ConfigDict(frozen=True)

    # The customer cancelled the whole order, or wants to start again. Applied before the lines.
    clear_cart: bool = False
    lines: tuple[ExtractedLine, ...] = ()
    # Set when the extractor is not sure enough of the order to act on it, so a person should take over.
    handoff_reason: str | None = None

    @property
    def needs_handoff(self) -> bool:
        return self.handoff_reason is not None


class OrderLine(BaseModel):
    model_config = ConfigDict(frozen=True)

    item: MenuItem
    quantity: int

    @property
    def total(self) -> Decimal:
        return self.item.price * self.quantity


class Order(BaseModel):
    """An order ready to be read back to the customer: every line is on the menu and in stock."""

    model_config = ConfigDict(frozen=True)

    lines: tuple[OrderLine, ...]

    @property
    def total(self) -> Decimal:
        return sum((line.total for line in self.lines), Decimal(0))
