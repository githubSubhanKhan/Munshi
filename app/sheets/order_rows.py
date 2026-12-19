"""The orders tab's layout, and a placed order as one row of it.

One row per order, in the order they were placed. Works on plain values only, so it is tested
without any network access.
"""

from datetime import tzinfo
from decimal import Decimal
from typing import Any

from app.models.order import OrderStatus, PlacedOrder

ORDER_COLUMNS = ("order_id", "placed_at", "customer_phone", "customer_name", "items", "item_ids", "total", "status")
# Counted from 1, as the sheet does.
STATUS_COLUMN = ORDER_COLUMNS.index("status") + 1


def order_row(placed: PlacedOrder, status: OrderStatus, timezone: tzinfo) -> list[Any]:
    """The order's cells, in the order of ORDER_COLUMNS."""
    local_time = placed.placed_at.astimezone(timezone)
    lines = placed.order.lines
    return [
        placed.order_id,
        # Text rather than a date value, with the zone named, so nobody has to guess which time it is.
        f"{local_time:%Y-%m-%d %H:%M:%S} {local_time.tzname()}",
        f"+{placed.customer_phone}",
        placed.customer_name or "",
        ", ".join(f"{line.quantity} x {line.item.display_name}" for line in lines),
        ", ".join(f"{line.quantity} x {line.item.item_id}" for line in lines),
        _number(placed.order.total),
        status.value,
    ]


def _number(amount: Decimal) -> int | float:
    """A sheet number: whole rupees stay whole."""
    return int(amount) if amount == amount.to_integral_value() else float(amount)
