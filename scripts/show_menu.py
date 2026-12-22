"""Print the current menu, prices and stock, read live from the menu sheet (the Phase 2 milestone).

Run from the project root:
    python -m scripts.show_menu
"""

import asyncio
import logging
import sys
import time

from app.sheets.errors import MenuError
from app.sheets.menu import get_menu_repository


def status(item) -> str:
    if not item.available:
        return "switched off"
    if item.stock_quantity <= 0:
        return "OUT OF STOCK"
    return "available"


async def main() -> int:
    # Shows rows that were skipped because of a bad cell.
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    started = time.perf_counter()
    try:
        items = await get_menu_repository().get_menu(force_refresh=True)
    except MenuError as exc:
        print(f"Could not read the menu: {exc}", file=sys.stderr)
        return 1
    elapsed = time.perf_counter() - started

    print(f"{len(items)} menu items, read live from the sheet in {elapsed:.1f}s\n")
    categories = list(dict.fromkeys(item.category or "Uncategorised" for item in items))
    for category in categories:
        print(category)
        for item in items:
            if (item.category or "Uncategorised") == category:
                print(
                    f"  {item.item_id:<13} {item.display_name:<28} Rs {item.price:>6,}"
                    f"   stock {item.stock_quantity:>4}   {status(item)}{'   special' if item.special else ''}"
                )
                if item.description:
                    print(f"  {'':<13} {item.description}")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
