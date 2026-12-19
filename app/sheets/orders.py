"""Places confirmed orders: checks the stock once more, takes it from the menu, and records the order.

The store has no transactions, so the steps run in an order that fails safe:
1. Read the menu fresh and check that every line can still be made, at the price read back to the
   customer. If not, nothing is written and the order is read back again.
2. Record the order as pending in the orders tab. If this fails, no stock was taken.
3. Take the stock of every line in one write to the menu tab.
4. Mark the order confirmed.
An order left pending means step 3 or 4 failed, so a person must check the stock for it.

Two orders confirmed at the same moment could both read the same stock count and each write its own
result, losing one of the two. So place() must only run while holding the stock lock
(SessionStore.stock_lock), which makes orders take their stock one after the other.
"""

import asyncio
import logging
import secrets
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, tzinfo
from functools import lru_cache
from typing import Any, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import get_settings
from app.models.menu import MenuItem, format_price
from app.models.order import Order, OrderLine, OrderStatus, PlacedOrder, PlaceOutcome, PlaceResult, QuotedLine
from app.sheets.errors import SheetsError
from app.sheets.google_source import get_google_sheets_store
from app.sheets.menu import MenuRepository, get_menu_repository
from app.sheets.menu_rows import read_menu_sheet
from app.sheets.order_rows import STATUS_COLUMN, order_row

logger = logging.getLogger(__name__)

# Order ids leave out 0, O, 1, I and L, which are easy to mix up when read out.
ORDER_ID_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
ORDER_ID_RANDOM_LENGTH = 4


class OrderStorage(Protocol):
    def fetch_rows(self) -> list[list[Any]]: ...

    def write_menu_cells(self, values: Mapping[tuple[int, int], Any]) -> None: ...

    def append_order_row(self, values: Sequence[Any]) -> int: ...

    def write_order_cell(self, row: int, column: int, value: Any) -> None: ...


def new_order_id(local_time: datetime) -> str:
    """The date the order was placed, then random letters: 261219-K4QX. Unique enough for one restaurant."""
    letters = "".join(secrets.choice(ORDER_ID_LETTERS) for _ in range(ORDER_ID_RANDOM_LENGTH))
    return f"{local_time:%y%m%d}-{letters}"


class OrderBook:
    def __init__(
        self,
        storage: OrderStorage,
        menu: MenuRepository,
        timezone: tzinfo = UTC,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        make_order_id: Callable[[datetime], str] = new_order_id,
    ) -> None:
        self._storage = storage
        self._menu = menu
        self._timezone = timezone
        self._clock = clock
        self._make_order_id = make_order_id

    async def place(self, quote: Sequence[QuotedLine], customer_phone: str, customer_name: str | None = None) -> PlaceResult:
        """Place the order exactly as it was read back to the customer. Never raises for a failure it knows about.

        Call only while holding the stock lock.
        """
        try:
            sheet = read_menu_sheet(await asyncio.to_thread(self._storage.fetch_rows))
        except SheetsError as exc:
            return PlaceResult(outcome=PlaceOutcome.FAILED, problem=f"The menu could not be read, so nothing was written: {exc}")
        # The freshest menu there is, so later answers use it too.
        self._menu.remember(sheet.items)
        by_id = {item.item_id: item for item in sheet.items}
        needed = _quantities(quote)
        if not needed or _changed_since_quoted(quote, needed, by_id):
            return PlaceResult(outcome=PlaceOutcome.MENU_CHANGED, menu=tuple(sheet.items))

        placed_at = self._clock()
        placed = PlacedOrder(
            order_id=self._make_order_id(placed_at.astimezone(self._timezone)),
            placed_at=placed_at,
            customer_phone=customer_phone,
            customer_name=customer_name,
            order=Order(lines=tuple(OrderLine(item=by_id[item_id], quantity=quantity) for item_id, quantity in needed.items())),
        )
        described = f"Order {placed.order_id} ({_describe(placed.order)})"

        try:
            row = await asyncio.to_thread(self._storage.append_order_row, order_row(placed, OrderStatus.PENDING, self._timezone))
        except SheetsError as exc:
            return PlaceResult(
                outcome=PlaceOutcome.FAILED, problem=f"{described} could not be recorded, so no stock was taken: {exc}"
            )

        new_stock = {item_id: by_id[item_id].stock_quantity - quantity for item_id, quantity in needed.items()}
        try:
            await asyncio.to_thread(
                self._storage.write_menu_cells,
                {sheet.stock_cells[item_id]: stock for item_id, stock in new_stock.items()},
            )
        except SheetsError as exc:
            # The write may or may not have reached the sheet, so the cached stock cannot be trusted.
            self._menu.forget()
            logger.error("%s is recorded as pending, but taking its stock failed: %s", described, exc)
            return PlaceResult(
                outcome=PlaceOutcome.NEEDS_CHECK,
                order=placed,
                problem=(
                    f"{described} is recorded as pending in row {row} of the orders tab, but taking its stock "
                    f"from the menu failed, so the stock may not have changed. Check the stock of these items, "
                    f"then set the order's status to confirmed. {exc}"
                ),
            )
        self._menu.remember(
            [item.model_copy(update={"stock_quantity": new_stock[item.item_id]}) if item.item_id in new_stock else item for item in sheet.items]
        )
        changes = ", ".join(f"{item_id} {by_id[item_id].stock_quantity} to {stock}" for item_id, stock in new_stock.items())
        logger.info("%s took stock: %s", described, changes)

        try:
            await asyncio.to_thread(self._storage.write_order_cell, row, STATUS_COLUMN, OrderStatus.CONFIRMED.value)
        except SheetsError as exc:
            logger.error("%s is placed, but its status could not be set to confirmed: %s", described, exc)
            return PlaceResult(
                outcome=PlaceOutcome.PLACED,
                order=placed,
                problem=(
                    f"{described} is placed and its stock taken, but its status in row {row} of the orders tab "
                    f"is still pending. Set it to confirmed. {exc}"
                ),
            )
        logger.info("%s placed by %s, row %d of the orders tab", described, customer_phone, row)
        return PlaceResult(outcome=PlaceOutcome.PLACED, order=placed)


def _quantities(quote: Sequence[QuotedLine]) -> dict[str, int]:
    """How many of each item the order takes. An item quoted on two lines is taken once, for both."""
    needed: dict[str, int] = {}
    for line in quote:
        needed[line.item_id] = needed.get(line.item_id, 0) + line.quantity
    return needed


def _changed_since_quoted(quote: Sequence[QuotedLine], needed: dict[str, int], by_id: dict[str, MenuItem]) -> bool:
    """True if any line can no longer be made exactly as it was read back to the customer."""
    for line in quote:
        item = by_id.get(line.item_id)
        if item is None or not item.available or item.price != line.unit_price:
            return True
    return any(quantity < 1 or quantity > by_id[item_id].stock_quantity for item_id, quantity in needed.items())


def _describe(order: Order) -> str:
    items = ", ".join(f"{line.quantity} x {line.item.item_id}" for line in order.lines)
    return f"{items}, total {format_price(order.total)}"


def restaurant_timezone(name: str) -> tzinfo:
    """The restaurant's time zone, for order times. Falls back to UTC, named as such, if the name is unknown."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        logger.error(
            "RESTAURANT_TIMEZONE=%r is not a time zone this server knows, so order times are written in UTC. "
            "Use a name such as Asia/Karachi, or install the tzdata package if the server has no time zone data.",
            name,
        )
        return UTC


@lru_cache
def get_order_book() -> OrderBook:
    return OrderBook(get_google_sheets_store(), get_menu_repository(), restaurant_timezone(get_settings().restaurant_timezone))
