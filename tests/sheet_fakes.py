"""The restaurant's sheet in memory, for testing what the app reads from it and writes to it."""

import threading
import time
from collections.abc import Mapping, Sequence
from typing import Any

from app.models.menu import MenuItem
from app.sheets.errors import MenuError, OrderError
from app.sheets.menu_rows import COLUMNS
from app.sheets.order_rows import ORDER_COLUMNS


def menu_rows(items: Sequence[MenuItem]) -> list[list[Any]]:
    """The menu tab's cells for these items, as the sheet returns them."""
    rows: list[list[Any]] = [list(COLUMNS)]
    for item in items:
        price = int(item.price) if item.price == item.price.to_integral_value() else float(item.price)
        rows.append([item.item_id, item.name, item.variant or "", item.category, price, item.stock_quantity, item.available])
    return rows


class FakeStorage:
    """Writes change the cells that later reads return. One step can be made to fail: "read",
    "append", "stock" or "status". read_delay makes every read slow, to let two orders overlap."""

    def __init__(self, rows: list[list[Any]], fail_on: str | None = None, read_delay: float = 0.0) -> None:
        self.rows = [list(row) for row in rows]
        self.orders: list[list[Any]] = [list(ORDER_COLUMNS)]
        # Every row as it was first written, before its status changed.
        self.appended: list[list[Any]] = []
        self.stock_writes: list[dict[tuple[int, int], Any]] = []
        self.fail_on = fail_on
        self.read_delay = read_delay
        self.reads = 0
        self._lock = threading.Lock()

    def fetch_rows(self) -> list[list[Any]]:
        with self._lock:
            self.reads += 1
            if self.fail_on == "read":
                raise MenuError("simulated read failure")
            rows = [list(row) for row in self.rows]
        # What was read stays what it was, however long the read takes.
        if self.read_delay:
            time.sleep(self.read_delay)
        return rows

    def write_menu_cells(self, values: Mapping[tuple[int, int], Any]) -> None:
        with self._lock:
            if self.fail_on == "stock":
                raise OrderError("simulated stock write failure")
            self.stock_writes.append(dict(values))
            for (row, column), value in values.items():
                self.rows[row - 1][column - 1] = value

    def append_order_row(self, values: Sequence[Any]) -> int:
        with self._lock:
            if self.fail_on == "append":
                raise OrderError("simulated append failure")
            self.appended.append(list(values))
            self.orders.append(list(values))
            return len(self.orders)

    def write_order_cell(self, row: int, column: int, value: Any) -> None:
        with self._lock:
            if self.fail_on == "status":
                raise OrderError("simulated status write failure")
            self.orders[row - 1][column - 1] = value

    def stock(self, item_id: str) -> int:
        stock_column = COLUMNS.index("stock_quantity")
        for row in self.rows[1:]:
            if row and row[0] == item_id:
                return row[stock_column]
        raise KeyError(item_id)
