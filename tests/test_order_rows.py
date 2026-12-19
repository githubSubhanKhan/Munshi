from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.models.order import Order, OrderLine, OrderStatus, PlacedOrder
from app.sheets.order_rows import ORDER_COLUMNS, STATUS_COLUMN, order_row
from tests.menu_samples import BIRYANI_FULL, RAITA, item


def placed(*lines: OrderLine, name: str | None = "Test Customer") -> PlacedOrder:
    return PlacedOrder(
        order_id="261219-K4QX",
        placed_at=datetime(2026, 12, 19, 9, 5, 33, tzinfo=UTC),
        customer_phone="923001234567",
        customer_name=name,
        order=Order(lines=lines),
    )


def test_row_has_one_cell_per_column_in_order():
    row = order_row(placed(OrderLine(item=BIRYANI_FULL, quantity=2), OrderLine(item=RAITA, quantity=1)), OrderStatus.PENDING, ZoneInfo("Asia/Karachi"))
    assert dict(zip(ORDER_COLUMNS, row, strict=True)) == {
        "order_id": "261219-K4QX",
        "placed_at": "2026-12-19 14:05:33 PKT",
        "customer_phone": "+923001234567",
        "customer_name": "Test Customer",
        "items": "2 x Chicken Biryani (Full), 1 x Raita",
        "item_ids": "2 x BIR-CHK-F, 1 x SID-RAITA",
        "total": 1780,
        "status": "pending",
    }


def test_status_column_is_the_last_one():
    assert ORDER_COLUMNS[STATUS_COLUMN - 1] == "status"


def test_time_in_utc_says_so():
    row = order_row(placed(OrderLine(item=RAITA, quantity=1)), OrderStatus.CONFIRMED, UTC)
    assert row[1] == "2026-12-19 09:05:33 UTC"
    assert row[-1] == "confirmed"


def test_total_is_a_sheet_number_whole_when_it_has_no_paisa():
    tea = item("DRK-TEA", "Tea", None, "Drinks", "99.50")
    row = order_row(placed(OrderLine(item=tea, quantity=1)), OrderStatus.PENDING, UTC)
    assert row[6] == 99.5
    assert isinstance(order_row(placed(OrderLine(item=RAITA, quantity=3)), OrderStatus.PENDING, UTC)[6], int)


def test_customer_without_a_name_gets_an_empty_cell():
    assert order_row(placed(OrderLine(item=RAITA, quantity=1), name=None), OrderStatus.PENDING, UTC)[3] == ""
