"""Turns the menu tab's cell values into MenuItem objects.

Works on plain cell values only, so it is tested without any network access.
"""

import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from app.models.menu import MenuItem
from app.sheets.errors import MenuError

logger = logging.getLogger(__name__)

COLUMNS = ("item_id", "name", "variant", "category", "price", "stock_quantity", "available")
# Optional, so a sheet without it still works: ticked for the restaurant's special dishes.
SPECIAL_COLUMN = "special"
# Optional too: the restaurant's own note about the dish, for questions such as "is it spicy?".
DESCRIPTION_COLUMN = "description"
OPTIONAL_COLUMNS = (SPECIAL_COLUMN, DESCRIPTION_COLUMN)
CHECKBOX_COLUMNS = {"available", SPECIAL_COLUMN}

TRUE_WORDS = {"true", "yes", "y", "1"}
# A blank available cell counts as not available, the same as an unticked checkbox.
FALSE_WORDS = {"false", "no", "n", "0", ""}


class RowError(ValueError):
    """A row that cannot become a MenuItem. The message names the cell that is wrong."""


@dataclass(frozen=True)
class MenuSheet:
    """The menu as read from the tab, and where each item's stock is kept, so an order can change it."""

    items: list[MenuItem]
    # item_id: (row, column) of the item's stock_quantity cell, both counted from 1 as the sheet does.
    stock_cells: dict[str, tuple[int, int]]


def parse_menu_rows(rows: list[list[Any]]) -> list[MenuItem]:
    """Read the menu from the tab's cells: a header row, then one row per sellable variant.

    Headers are matched loosely ("Stock Quantity" works for stock_quantity) and columns may be in
    any order. Blank rows are ignored. A row with a bad cell is logged and skipped instead of
    failing the whole menu, so one typo by restaurant staff does not take every item offline.
    """
    return read_menu_sheet(rows).items


def read_menu_sheet(rows: list[list[Any]]) -> MenuSheet:
    """The same as parse_menu_rows, plus the cell holding each item's stock."""
    if not rows:
        raise MenuError("The menu tab is empty. Its first row must hold the headers: " + ", ".join(COLUMNS))
    header = [column_key(cell) for cell in rows[0]]
    missing = [column for column in COLUMNS if column not in header]
    if missing:
        found = ", ".join(str(cell).strip() for cell in rows[0] if str(cell).strip()) or "none"
        raise MenuError(f"The menu tab is missing the column(s) {', '.join(missing)}. Headers found: {found}.")
    positions = {column: header.index(column) for column in COLUMNS}
    positions.update({column: header.index(column) for column in OPTIONAL_COLUMNS if column in header})
    stock_column = positions["stock_quantity"] + 1

    items: list[MenuItem] = []
    stock_cells: dict[str, tuple[int, int]] = {}
    seen_ids: set[str] = set()
    # Row numbers as the sheet shows them: the header is row 1.
    for row_number, row in enumerate(rows[1:], start=2):
        cells = {column: row[index] if index < len(row) else "" for column, index in positions.items()}
        # An unticked checkbox alone on an otherwise empty row is not an item.
        if all(_text(value) == "" for column, value in cells.items() if column not in CHECKBOX_COLUMNS):
            continue
        try:
            item = _parse_row(cells)
        except RowError as exc:
            logger.warning("Menu row %d skipped: %s", row_number, exc)
            continue
        if item.item_id in seen_ids:
            logger.warning("Menu row %d skipped: item_id %r is already used by an earlier row", row_number, item.item_id)
            continue
        seen_ids.add(item.item_id)
        items.append(item)
        stock_cells[item.item_id] = (row_number, stock_column)
    return MenuSheet(items=items, stock_cells=stock_cells)


def _parse_row(cells: dict[str, Any]) -> MenuItem:
    item_id = _text(cells["item_id"])
    name = _text(cells["name"])
    if not item_id:
        raise RowError("item_id is blank")
    if not name:
        raise RowError("name is blank")
    return MenuItem(
        item_id=item_id,
        name=name,
        variant=_text(cells["variant"]) or None,
        category=_text(cells["category"]),
        price=_amount(cells["price"], "price"),
        stock_quantity=_whole_number(cells["stock_quantity"], "stock_quantity"),
        available=_flag(cells["available"]),
        special=_special(cells.get(SPECIAL_COLUMN, ""), item_id),
        # On one line, since the model gets one line per dish.
        description=" ".join(_text(cells.get(DESCRIPTION_COLUMN, "")).split()),
    )


def column_key(header: Any) -> str:
    """'Stock Quantity', 'stock-quantity' and 'stock_quantity' all become stock_quantity."""
    return "_".join(str(header).strip().lower().replace("-", " ").replace("_", " ").split())


def _text(value: Any) -> str:
    """A cell as trimmed text. A whole number loses the ".0" a sheet may add, so item id 101 stays "101"."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _amount(value: Any, column: str) -> Decimal:
    """A number of zero or more. Accepts thousands separators, such as 1,200."""
    if isinstance(value, bool):
        raise RowError(f"{column} must be a number, got {value!r}")
    text = _text(value).replace(",", "")
    if not text:
        raise RowError(f"{column} is blank")
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise RowError(f"{column} must be a number, got {value!r}") from None
    if not number.is_finite() or number < 0:
        raise RowError(f"{column} must be zero or more, got {value!r}")
    return number


def _whole_number(value: Any, column: str) -> int:
    number = _amount(value, column)
    if number != number.to_integral_value():
        raise RowError(f"{column} must be a whole number, got {value!r}")
    return int(number)


def _special(value: Any, item_id: str) -> bool:
    """Whether the dish is marked special. A bad cell here is not worth taking the dish off the menu for."""
    try:
        return _flag(value)
    except RowError:
        logger.warning("special for %s must be TRUE or FALSE, got %r. Treated as not special.", item_id, value)
        return False


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = _text(value).lower()
    if text in TRUE_WORDS:
        return True
    if text in FALSE_WORDS:
        return False
    raise RowError(f"available must be TRUE or FALSE (a ticked or unticked checkbox), got {value!r}")
