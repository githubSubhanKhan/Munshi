import asyncio
import threading
import time

import pytest

from app.sheets.errors import MenuError
from app.sheets.menu import MenuRepository
from app.sheets.menu_rows import COLUMNS

HEADER = list(COLUMNS)


class FakeSource:
    """Stands in for the Google Sheets read. Counts reads, and can be made slow or failing."""

    def __init__(self, stock: int = 20, delay: float = 0.0) -> None:
        self.stock = stock
        self.delay = delay
        self.fail = False
        self.calls = 0
        self._lock = threading.Lock()

    def fetch_rows(self):
        with self._lock:
            self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise MenuError("simulated sheet failure")
        return [HEADER, ["BIR-H", "Chicken Biryani", "Half", "Rice", 450, self.stock, True]]


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_repository(source: FakeSource, clock: FakeClock | None = None, cache_seconds: float = 30) -> MenuRepository:
    return MenuRepository(source.fetch_rows, cache_seconds, clock or FakeClock())


def test_menu_is_read_from_the_source():
    source = FakeSource()
    [item] = asyncio.run(make_repository(source).get_menu())
    assert item.item_id == "BIR-H"
    assert source.calls == 1


def test_second_read_within_the_cache_interval_uses_the_cache():
    source, clock = FakeSource(), FakeClock()
    repository = make_repository(source, clock)

    async def scenario():
        await repository.get_menu()
        source.stock = 5
        clock.now += 29
        return await repository.get_menu()

    [item] = asyncio.run(scenario())
    assert source.calls == 1
    assert item.stock_quantity == 20


def test_menu_is_read_again_once_the_cache_interval_passes():
    source, clock = FakeSource(), FakeClock()
    repository = make_repository(source, clock)

    async def scenario():
        await repository.get_menu()
        source.stock = 5
        clock.now += 30
        return await repository.get_menu()

    [item] = asyncio.run(scenario())
    assert source.calls == 2
    assert item.stock_quantity == 5


def test_force_refresh_skips_the_cache():
    source = FakeSource()
    repository = make_repository(source)

    async def scenario():
        await repository.get_menu()
        source.stock = 3
        return await repository.get_menu(force_refresh=True)

    [item] = asyncio.run(scenario())
    assert source.calls == 2
    assert item.stock_quantity == 3


def test_simultaneous_requests_read_the_source_once():
    source = FakeSource(delay=0.05)
    repository = make_repository(source)

    async def scenario():
        return await asyncio.gather(*(repository.get_menu() for _ in range(10)))

    results = asyncio.run(scenario())
    assert source.calls == 1
    assert all(len(menu) == 1 for menu in results)


def test_failed_read_raises_and_the_next_call_tries_again():
    source = FakeSource()
    source.fail = True
    repository = make_repository(source)

    async def scenario():
        with pytest.raises(MenuError, match="simulated"):
            await repository.get_menu()
        source.fail = False
        return await repository.get_menu()

    assert len(asyncio.run(scenario())) == 1
    assert source.calls == 2


def test_changing_the_returned_list_does_not_change_the_cache():
    repository = make_repository(FakeSource())

    async def scenario():
        first = await repository.get_menu()
        first.clear()
        return await repository.get_menu()

    assert len(asyncio.run(scenario())) == 1
