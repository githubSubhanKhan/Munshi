"""Placing a confirmed order: a fresh stock check, then a pending row, the stock taken, and the row confirmed.

No network: the sheet is kept in memory (tests/sheet_fakes.py).
"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.models.order import PlaceOutcome, QuotedLine
from app.sheets.menu import MenuRepository
from app.sheets.order_rows import ORDER_COLUMNS
from app.sheets.orders import ORDER_ID_LETTERS, OrderBook, new_order_id, restaurant_timezone
from tests.sheet_fakes import FakeStorage

PHONE = "923001234567"
NAME = "Test Customer"
# 14:05:33 in Karachi.
PLACED_AT = datetime(2026, 12, 19, 9, 5, 33, tzinfo=UTC)
KARACHI = ZoneInfo("Asia/Karachi")
STOCK_COLUMN = 6
STATUS = ORDER_COLUMNS.index("status")


def sheet_rows():
    """Rows 2 to 6 of the menu tab. Row 4 is blank, so row numbers and list positions differ."""
    return [
        ["item_id", "name", "variant", "category", "price", "stock_quantity", "available"],
        ["BIR-CHK-H", "Chicken Biryani", "Half", "Rice", 450, 20, True],
        ["BIR-CHK-F", "Chicken Biryani", "Full", "Rice", 850, 3, True],
        ["", "", "", "", "", "", False],
        ["SID-RAITA", "Raita", "", "Sides", 80, 40, True],
        ["BBQ-MALAI", "Malai Boti", "", "BBQ", 750, 12, False],
    ]


def make_book(storage: FakeStorage, menu: MenuRepository | None = None, timezone=KARACHI, placed_at=PLACED_AT) -> OrderBook:
    return OrderBook(
        storage,
        menu or MenuRepository(storage.fetch_rows, cache_seconds=30),
        timezone,
        clock=lambda: placed_at,
        make_order_id=lambda local_time: f"{local_time:%y%m%d}-TEST",
    )


def quote(*lines: tuple[str, int, str]) -> list[QuotedLine]:
    return [QuotedLine(item_id=item_id, quantity=quantity, unit_price=Decimal(price)) for item_id, quantity, price in lines]


BIRYANI_AND_RAITA = quote(("BIR-CHK-F", 2, "850"), ("SID-RAITA", 1, "80"))


def place(book: OrderBook, lines: list[QuotedLine], phone: str = PHONE):
    return asyncio.run(book.place(lines, phone, NAME))


# Placing an order


def test_order_takes_its_stock_and_is_recorded_as_confirmed():
    storage = FakeStorage(sheet_rows())
    result = place(make_book(storage), BIRYANI_AND_RAITA)
    assert result.outcome is PlaceOutcome.PLACED
    assert result.problem is None
    assert storage.stock("BIR-CHK-F") == 1
    assert storage.stock("SID-RAITA") == 39
    # One write for the whole order, to the stock cells of rows 3 and 5.
    assert storage.stock_writes == [{(3, STOCK_COLUMN): 1, (5, STOCK_COLUMN): 39}]
    assert len(storage.orders) == 2
    assert storage.orders[1][STATUS] == "confirmed"


def test_order_is_written_as_pending_before_its_stock_is_taken():
    storage = FakeStorage(sheet_rows())
    place(make_book(storage), BIRYANI_AND_RAITA)
    assert storage.appended[0][STATUS] == "pending"


def test_order_row_holds_the_whole_order_in_the_restaurants_time():
    storage = FakeStorage(sheet_rows())
    place(make_book(storage), BIRYANI_AND_RAITA)
    assert storage.orders[1] == [
        "261219-TEST",
        "2026-12-19 14:05:33 PKT",
        "+923001234567",
        "Test Customer",
        "2 x Chicken Biryani (Full), 1 x Raita",
        "2 x BIR-CHK-F, 1 x SID-RAITA",
        1780,
        "confirmed",
    ]


def test_placed_order_is_priced_from_the_menu():
    result = place(make_book(FakeStorage(sheet_rows())), BIRYANI_AND_RAITA)
    placed = result.order
    assert placed.order_id == "261219-TEST"
    assert placed.customer_phone == PHONE
    assert placed.customer_name == NAME
    assert [(line.item.item_id, line.quantity) for line in placed.order.lines] == [("BIR-CHK-F", 2), ("SID-RAITA", 1)]
    assert placed.order.total == Decimal("1780")


def test_order_number_uses_the_restaurants_date():
    # 21:00 UTC on the 19th is 02:00 on the 20th in Karachi.
    late = datetime(2026, 12, 19, 21, 0, tzinfo=UTC)
    storage = FakeStorage(sheet_rows())
    result = place(make_book(storage, placed_at=late), BIRYANI_AND_RAITA)
    assert result.order.order_id == "261220-TEST"
    assert storage.orders[1][1] == "2026-12-20 02:00:00 PKT"


def test_same_item_on_two_lines_is_taken_once_for_both():
    storage = FakeStorage(sheet_rows())
    result = place(make_book(storage), quote(("BIR-CHK-H", 1, "450"), ("BIR-CHK-H", 2, "450")))
    assert result.outcome is PlaceOutcome.PLACED
    assert storage.stock("BIR-CHK-H") == 17
    assert [(line.item.item_id, line.quantity) for line in result.order.order.lines] == [("BIR-CHK-H", 3)]


def test_order_taking_the_last_ones_leaves_zero():
    storage = FakeStorage(sheet_rows())
    assert place(make_book(storage), quote(("BIR-CHK-F", 3, "850"))).outcome is PlaceOutcome.PLACED
    assert storage.stock("BIR-CHK-F") == 0


def test_cached_menu_shows_the_new_stock_without_reading_the_sheet_again():
    storage = FakeStorage(sheet_rows())
    menu = MenuRepository(storage.fetch_rows, cache_seconds=30)
    place(make_book(storage, menu), BIRYANI_AND_RAITA)
    reads = storage.reads
    by_id = {item.item_id: item for item in asyncio.run(menu.get_menu())}
    assert by_id["BIR-CHK-F"].stock_quantity == 1
    assert by_id["SID-RAITA"].stock_quantity == 39
    assert by_id["BIR-CHK-H"].stock_quantity == 20
    assert storage.reads == reads


def test_stock_is_checked_on_a_fresh_read_not_the_cache():
    storage = FakeStorage(sheet_rows())
    menu = MenuRepository(storage.fetch_rows, cache_seconds=30)
    asyncio.run(menu.get_menu())
    # Staff sell the last full biryanis at the counter after the menu was cached.
    storage.rows[2][STOCK_COLUMN - 1] = 0
    result = place(make_book(storage, menu), quote(("BIR-CHK-F", 1, "850")))
    assert result.outcome is PlaceOutcome.MENU_CHANGED
    assert storage.stock_writes == []


# The order changed since it was read back: nothing is written


@pytest.mark.parametrize(
    ("lines", "reason"),
    [
        (quote(("BIR-CHK-F", 4, "850")), "only 3 left"),
        (quote(("BBQ-MALAI", 1, "750")), "switched off"),
        (quote(("BIR-BEEF-F", 1, "950")), "no longer on the menu"),
        (quote(("BIR-CHK-F", 1, "800")), "price went up since it was quoted"),
        (quote(("BIR-CHK-F", 0, "850")), "a quantity of zero"),
        ([], "nothing to place"),
    ],
)
def test_order_that_cannot_be_made_as_read_back_changes_nothing(lines, reason):
    storage = FakeStorage(sheet_rows())
    result = place(make_book(storage), lines)
    assert result.outcome is PlaceOutcome.MENU_CHANGED, reason
    assert storage.stock_writes == []
    assert storage.appended == []
    # The menu as it is now, for reading the order back again.
    assert {item.item_id: item.stock_quantity for item in result.menu}["BIR-CHK-F"] == 3


def test_second_order_sees_the_stock_the_first_one_took():
    storage = FakeStorage(sheet_rows())
    book = make_book(storage)
    assert place(book, quote(("BIR-CHK-F", 2, "850"))).outcome is PlaceOutcome.PLACED
    assert place(book, quote(("BIR-CHK-F", 2, "850"))).outcome is PlaceOutcome.MENU_CHANGED
    assert storage.stock("BIR-CHK-F") == 1


# Failures: what was written decides what a person must check


def test_unreadable_menu_writes_nothing():
    storage = FakeStorage(sheet_rows(), fail_on="read")
    result = place(make_book(storage), BIRYANI_AND_RAITA)
    assert result.outcome is PlaceOutcome.FAILED
    assert "nothing was written" in result.problem
    assert storage.appended == []


def test_order_that_cannot_be_recorded_takes_no_stock():
    storage = FakeStorage(sheet_rows(), fail_on="append")
    result = place(make_book(storage), BIRYANI_AND_RAITA)
    assert result.outcome is PlaceOutcome.FAILED
    assert "no stock was taken" in result.problem
    assert "simulated append failure" in result.problem
    assert storage.stock_writes == []
    assert storage.stock("BIR-CHK-F") == 3


def test_failed_stock_update_leaves_the_order_pending_for_a_person(caplog):
    storage = FakeStorage(sheet_rows(), fail_on="stock")
    menu = MenuRepository(storage.fetch_rows, cache_seconds=30)
    result = place(make_book(storage, menu), BIRYANI_AND_RAITA)
    assert result.outcome is PlaceOutcome.NEEDS_CHECK
    assert result.order.order_id == "261219-TEST"
    assert "pending in row 2 of the orders tab" in result.problem
    assert "2 x BIR-CHK-F, 1 x SID-RAITA" in result.problem
    assert storage.orders[1][STATUS] == "pending"
    assert "taking its stock failed" in caplog.text
    # The stock may or may not have changed, so the next question reads the sheet again.
    reads = storage.reads
    asyncio.run(menu.get_menu())
    assert storage.reads == reads + 1


def test_failed_status_update_still_places_the_order_and_says_what_to_fix():
    storage = FakeStorage(sheet_rows(), fail_on="status")
    result = place(make_book(storage), BIRYANI_AND_RAITA)
    assert result.outcome is PlaceOutcome.PLACED
    assert "still pending" in result.problem
    assert "row 2" in result.problem
    assert storage.stock("BIR-CHK-F") == 1
    assert storage.orders[1][STATUS] == "pending"


# Two orders at the same moment


def two_orders_at_once(book: OrderBook, lock: bool):
    async def confirm(phone: str, stock_lock: asyncio.Lock | None):
        if stock_lock is None:
            return await book.place(quote(("BIR-CHK-F", 2, "850")), phone)
        async with stock_lock:
            return await book.place(quote(("BIR-CHK-F", 2, "850")), phone)

    async def main():
        stock_lock = asyncio.Lock() if lock else None
        return await asyncio.gather(confirm("923001111111", stock_lock), confirm("923002222222", stock_lock))

    return asyncio.run(main())


def test_with_the_stock_lock_two_orders_take_stock_one_after_the_other():
    storage = FakeStorage(sheet_rows(), read_delay=0.05)
    results = two_orders_at_once(make_book(storage), lock=True)
    assert sorted(result.outcome for result in results) == sorted([PlaceOutcome.PLACED, PlaceOutcome.MENU_CHANGED])
    assert storage.stock("BIR-CHK-F") == 1
    assert len(storage.orders) == 2


def test_without_the_stock_lock_two_orders_would_both_sell_the_same_stock():
    # Shows why place() must run under the stock lock: both orders read 3 left and both are placed,
    # selling 4 of 3, and the stock count ends up wrong.
    storage = FakeStorage(sheet_rows(), read_delay=0.05)
    results = two_orders_at_once(make_book(storage), lock=False)
    assert [result.outcome for result in results] == [PlaceOutcome.PLACED, PlaceOutcome.PLACED]
    assert storage.stock("BIR-CHK-F") == 1


# Order numbers and time zones


def test_order_number_is_the_date_then_letters_that_are_hard_to_mix_up():
    order_id = new_order_id(datetime(2026, 12, 19, 14, 5))
    date, letters = order_id.split("-")
    assert date == "261219"
    assert len(letters) == 4
    assert set(letters) <= set(ORDER_ID_LETTERS)
    assert not set("0O1IL") & set(ORDER_ID_LETTERS)


def test_unknown_time_zone_falls_back_to_utc(caplog):
    assert restaurant_timezone("Not/AZone") is UTC
    assert "RESTAURANT_TIMEZONE" in caplog.text


def test_known_time_zone_is_used():
    assert restaurant_timezone("Asia/Karachi") == KARACHI
