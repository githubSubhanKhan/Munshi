"""Orders: what the order extractor read from a customer message, the order built from it, and the
order once it is placed."""

from datetime import datetime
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


class QuotedLine(BaseModel):
    """One line of an order as the bot read it back to the customer, at the price it quoted."""

    model_config = ConfigDict(frozen=True)

    item_id: str
    quantity: int
    unit_price: Decimal


class OrderStatus(StrEnum):
    # The customer confirmed and the order is being placed: its stock may not be taken yet. A row
    # left pending means the bot stopped partway, so a person must check the stock for that order.
    PENDING = "pending"
    # The stock is taken and the order is final.
    CONFIRMED = "confirmed"


class PlacedOrder(BaseModel):
    model_config = ConfigDict(frozen=True)

    # Short and easy to read out, for example 261219-K4QX. Given to the customer.
    order_id: str
    placed_at: datetime
    customer_phone: str
    customer_name: str | None = None
    order: Order


class PlaceOutcome(StrEnum):
    # The stock is taken and the order recorded. The order is final.
    PLACED = "placed"
    # Something in the order changed since it was read back (sold out, switched off, not enough
    # stock, or a new price), so it must be read back again. Nothing was written.
    MENU_CHANGED = "menu_changed"
    # The order could not be placed, and nothing that would need undoing was written.
    FAILED = "failed"
    # The order was recorded as pending, but taking its stock failed partway, so a person must check it.
    NEEDS_CHECK = "needs_check"


class PlaceResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    outcome: PlaceOutcome
    # For PLACED and NEEDS_CHECK.
    order: PlacedOrder | None = None
    # For MENU_CHANGED: the menu as it is now.
    menu: tuple[MenuItem, ...] = ()
    # What went wrong and what a person should check. Set for FAILED and NEEDS_CHECK, and for a
    # PLACED order whose status could not be set to confirmed.
    problem: str | None = None
