"""Menu access for the rest of the app: the current menu, read from the store and cached briefly."""

import asyncio
import logging
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Any

from app.config import get_settings
from app.models.menu import MenuItem
from app.sheets.google_source import GoogleSheetsMenuSource
from app.sheets.menu_rows import parse_menu_rows

logger = logging.getLogger(__name__)


class MenuRepository:
    def __init__(
        self,
        fetch_rows: Callable[[], list[list[Any]]],
        cache_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch_rows = fetch_rows
        self._cache_seconds = cache_seconds
        self._clock = clock
        self._items: list[MenuItem] | None = None
        self._fetched_at = 0.0
        # Many customers asking at once should cause one read of the sheet, not one each.
        self._lock = asyncio.Lock()

    async def get_menu(self, force_refresh: bool = False) -> list[MenuItem]:
        """The menu, read from the store at most once per cache interval.

        force_refresh skips the cache, for when slightly old data is not acceptable, such as checking
        stock right before an order is confirmed. Raises MenuError if the menu cannot be read.
        """
        async with self._lock:
            fresh = self._items is not None and self._clock() - self._fetched_at < self._cache_seconds
            if fresh and not force_refresh:
                return list(self._items)
            rows = await asyncio.to_thread(self._fetch_rows)
            items = parse_menu_rows(rows)
            self._items = items
            self._fetched_at = self._clock()
            logger.info("Menu loaded: %d items", len(items))
            return list(items)


@lru_cache
def get_menu_repository() -> MenuRepository:
    settings = get_settings()
    source = GoogleSheetsMenuSource(
        settings.google_sheets_credentials_path,
        settings.google_sheet_id,
        settings.google_sheets_menu_tab,
    )
    return MenuRepository(source.fetch_rows, settings.menu_cache_seconds)
