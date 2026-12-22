import logging
from decimal import Decimal

import pytest

from app.sheets.errors import MenuError
from app.sheets.menu_rows import COLUMNS, parse_menu_rows, read_menu_sheet

HEADER = list(COLUMNS)


def row(item_id="BIR-H", name="Chicken Biryani", variant="Half", category="Rice", price=450, stock=20, available=True):
    return [item_id, name, variant, category, price, stock, available]


def test_valid_rows_become_menu_items():
    items = parse_menu_rows([HEADER, row(), row("PUL", "Chicken Pulao", "", "Rice", 700, 0, False)])
    biryani, pulao = items
    assert biryani.item_id == "BIR-H"
    assert biryani.display_name == "Chicken Biryani (Half)"
    assert biryani.price == Decimal("450")
    assert biryani.stock_quantity == 20
    assert biryani.available is True
    assert biryani.can_be_ordered
    assert pulao.variant is None
    assert pulao.display_name == "Chicken Pulao"
    assert not pulao.can_be_ordered


def test_headers_are_matched_loosely_and_in_any_order():
    header = ["Available", " Stock Quantity ", "Price", "Category", "Variant", "Name", "Item-ID"]
    [item] = parse_menu_rows([header, [True, 5, 300, "BBQ", "", "Seekh Kabab", "BBQ-1"]])
    assert item.item_id == "BBQ-1"
    assert item.name == "Seekh Kabab"
    assert item.stock_quantity == 5
    assert item.price == Decimal("300")


def test_extra_columns_are_ignored():
    [item] = parse_menu_rows([HEADER + ["notes"], row() + ["spicy"]])
    assert item.item_id == "BIR-H"


def test_missing_columns_are_named_in_the_error():
    header = [c for c in HEADER if c not in ("price", "available")]
    with pytest.raises(MenuError, match="price, available"):
        parse_menu_rows([header])


def test_empty_tab_is_an_error():
    with pytest.raises(MenuError, match="empty"):
        parse_menu_rows([])


def test_header_only_gives_an_empty_menu():
    assert parse_menu_rows([HEADER]) == []


def test_blank_rows_are_ignored_even_with_an_unticked_checkbox():
    rows = [HEADER, ["", "", "", "", "", "", ""], ["", "", "", "", "", "", False], row(), []]
    assert [item.item_id for item in parse_menu_rows(rows)] == ["BIR-H"]


def test_short_rows_are_padded_with_blanks():
    # The Sheets API leaves out trailing empty cells, and a blank available cell means not available.
    [item] = parse_menu_rows([HEADER, ["BIR-H", "Chicken Biryani", "Half", "Rice", 450, 20]])
    assert item.available is False


@pytest.mark.parametrize(
    "price, expected",
    [(450, "450"), (450.0, "450"), (99.5, "99.5"), ("1,200", "1200"), (" 850 ", "850"), (0, "0")],
)
def test_price_formats(price, expected):
    [item] = parse_menu_rows([HEADER, row(price=price)])
    assert item.price == Decimal(expected)


@pytest.mark.parametrize(
    "value, expected",
    [(True, True), (False, False), ("TRUE", True), ("false", False), ("Yes", True), ("no", False), ("1", True),
     (0, False), (1.0, True), ("", False)],
)
def test_available_formats(value, expected):
    [item] = parse_menu_rows([HEADER, row(available=value)])
    assert item.available is expected


def test_numeric_item_id_keeps_its_plain_form():
    [item] = parse_menu_rows([HEADER, row(item_id=101.0)])
    assert item.item_id == "101"


@pytest.mark.parametrize(
    "bad_row, reason",
    [
        (row(item_id=""), "item_id is blank"),
        (row(name="  "), "name is blank"),
        (row(price="abc"), "price must be a number"),
        (row(price=""), "price is blank"),
        (row(price=-10), "price must be zero or more"),
        (row(price="NaN"), "price must be zero or more"),
        (row(price=True), "price must be a number"),
        (row(stock=2.5), "stock_quantity must be a whole number"),
        (row(stock=-1), "stock_quantity must be zero or more"),
        (row(stock=""), "stock_quantity is blank"),
        (row(available="maybe"), "available must be TRUE or FALSE"),
    ],
)
def test_bad_row_is_skipped_with_a_warning_and_the_rest_kept(bad_row, reason, caplog):
    good = row(item_id="GOOD")
    with caplog.at_level(logging.WARNING, logger="app.sheets.menu_rows"):
        items = parse_menu_rows([HEADER, bad_row, good])
    assert [item.item_id for item in items] == ["GOOD"]
    assert "Menu row 2 skipped" in caplog.text
    assert reason in caplog.text


def test_duplicate_item_id_keeps_the_first_row(caplog):
    with caplog.at_level(logging.WARNING, logger="app.sheets.menu_rows"):
        items = parse_menu_rows([HEADER, row(price=450), row(price=999)])
    assert [item.price for item in items] == [Decimal("450")]
    assert "Menu row 3 skipped" in caplog.text
    assert "already used" in caplog.text


def test_menu_items_cannot_be_changed_in_place():
    [item] = parse_menu_rows([HEADER, row()])
    with pytest.raises(Exception):
        item.stock_quantity = 0


# The optional special column


def test_special_column_is_optional():
    [item] = parse_menu_rows([HEADER, row()])
    assert item.special is False


@pytest.mark.parametrize("value, expected", [(True, True), ("yes", True), (False, False), ("", False)])
def test_special_is_read_when_the_column_is_there(value, expected):
    [item] = parse_menu_rows([HEADER + ["Special"], row() + [value]])
    assert item.special is expected


def test_bad_special_cell_keeps_the_dish_on_the_menu(caplog):
    with caplog.at_level(logging.WARNING, logger="app.sheets.menu_rows"):
        [item] = parse_menu_rows([HEADER + ["special"], row() + ["maybe"]])
    assert item.special is False
    assert "special for BIR-H" in caplog.text


def test_row_with_only_unticked_checkboxes_is_blank(caplog):
    rows = [HEADER + ["special"], ["", "", "", "", "", "", False, False], row() + [True]]
    assert [item.item_id for item in parse_menu_rows(rows)] == ["BIR-H"]
    assert "skipped" not in caplog.text


def test_special_column_before_the_stock_column_moves_the_stock_cell():
    sheet = read_menu_sheet([["special"] + HEADER, [True] + row()])
    assert sheet.stock_cells == {"BIR-H": (2, 7)}


# The optional description column


def test_description_column_is_optional():
    [item] = parse_menu_rows([HEADER, row()])
    assert item.description == ""


def test_description_is_read_onto_one_line():
    [noted, blank] = parse_menu_rows(
        [HEADER + ["Description"], row() + ["  Medium spicy,\nserved with raita "], row("BIR-F") + [""]]
    )
    assert noted.description == "Medium spicy, served with raita"
    assert blank.description == ""


# Where each item's stock is kept, for taking stock when an order is placed


def test_stock_cell_is_the_items_row_and_the_stock_column():
    sheet = read_menu_sheet([HEADER, row("BIR-H"), row("BIR-F")])
    assert sheet.stock_cells == {"BIR-H": (2, 6), "BIR-F": (3, 6)}


def test_stock_cell_follows_the_stock_column_wherever_it_is():
    header = ["Stock Quantity", "Available", "Price", "Category", "Variant", "Name", "Item ID"]
    sheet = read_menu_sheet([header, [5, True, 300, "BBQ", "", "Seekh Kabab", "BBQ-1"]])
    assert sheet.stock_cells == {"BBQ-1": (2, 1)}


def test_stock_cells_skip_blank_and_bad_rows_without_losing_count():
    rows = [HEADER, row("BIR-H"), [], row("BAD", price="free"), row("BIR-F"), row("BIR-H", name="Second row with the same id")]
    sheet = read_menu_sheet(rows)
    assert [item.item_id for item in sheet.items] == ["BIR-H", "BIR-F"]
    # The first row with an id is the one the menu shows, so it is the one whose stock changes.
    assert sheet.stock_cells == {"BIR-H": (2, 6), "BIR-F": (5, 6)}
