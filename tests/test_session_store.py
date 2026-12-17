import asyncio

import fakeredis
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.models.session import MAX_HISTORY_TURNS, MAX_TURN_CHARS, CartLine, Session, Speaker, Stage
from app.session.store import InMemorySessionStore, RedisSessionStore, SessionError


def run(coro):
    return asyncio.run(coro)


def sample_session(phone: str = "923001234567") -> Session:
    session = Session(phone=phone, cart=[CartLine(item_id="BIR-CHK-F", quantity=2)], stage=Stage.AWAITING_CONFIRMATION)
    session.remember(Speaker.CUSTOMER, "2 full chicken biryani")
    session.remember(Speaker.BOT, "Here is your order: ...")
    return session


class BrokenRedis:
    """Every command fails as if Redis were not running."""

    def __getattr__(self, name):
        async def fail(*args, **kwargs):
            raise RedisConnectionError("Error 111 connecting to localhost:6379. Connection refused.")

        if name == "lock":
            return lambda *args, **kwargs: BrokenLock()
        return fail


class BrokenLock:
    async def acquire(self):
        raise RedisConnectionError("Connection refused.")


@pytest.fixture
def redis_client():
    return fakeredis.FakeAsyncRedis()


@pytest.fixture(params=["redis", "memory"])
def store(request, redis_client):
    if request.param == "redis":
        return RedisSessionStore(redis_client, ttl_seconds=7200)
    return InMemorySessionStore(ttl_seconds=7200)


# Both stores behave the same


def test_unknown_customer_gets_a_new_session(store):
    session = run(store.load("923009999999"))
    assert session == Session(phone="923009999999")
    assert session.stage is Stage.IDLE


def test_saved_session_loads_back_the_same(store):
    run(store.save(sample_session()))
    assert run(store.load("923001234567")) == sample_session()


def test_loaded_session_is_a_copy(store):
    original = sample_session()
    run(store.save(original))
    original.cart.append(CartLine(item_id="SID-RAITA", quantity=1))
    assert len(run(store.load("923001234567")).cart) == 1


def test_sessions_are_kept_apart_by_phone(store):
    run(store.save(sample_session("923001111111")))
    assert run(store.load("923002222222")).cart == []


def test_message_id_is_a_repeat_only_the_second_time(store):
    assert run(store.is_repeat("wamid.1")) is False
    assert run(store.is_repeat("wamid.1")) is True
    assert run(store.is_repeat("wamid.2")) is False


def test_lock_lets_one_message_per_customer_through_at_a_time(store):
    order: list[str] = []

    async def handle(name: str, phone: str):
        async with store.lock(phone):
            order.append(f"{name} start")
            await asyncio.sleep(0.05)
            order.append(f"{name} end")

    async def main():
        await asyncio.gather(handle("first", "923001"), handle("second", "923001"))

    run(main())
    assert order in (
        ["first start", "first end", "second start", "second end"],
        ["second start", "second end", "first start", "first end"],
    )


def test_different_customers_do_not_wait_for_each_other(store):
    order: list[str] = []

    async def handle(name: str, phone: str):
        async with store.lock(phone):
            order.append(f"{name} start")
            await asyncio.sleep(0.05)
            order.append(f"{name} end")

    async def main():
        await asyncio.gather(handle("a", "923001"), handle("b", "923002"))

    run(main())
    assert order[:2] == ["a start", "b start"]


# Redis specifics


def test_redis_session_expires_after_the_ttl(redis_client):
    store = RedisSessionStore(redis_client, ttl_seconds=7200)
    run(store.save(sample_session()))
    ttl = run(redis_client.ttl("munshi:session:923001234567"))
    assert 7190 < ttl <= 7200


def test_redis_seen_message_ids_expire(redis_client):
    store = RedisSessionStore(redis_client, ttl_seconds=7200)
    run(store.is_repeat("wamid.1"))
    assert run(redis_client.ttl("munshi:seen:wamid.1")) > 0


def test_redis_damaged_session_starts_over(redis_client, caplog):
    run(redis_client.set("munshi:session:923001234567", b"{not json"))
    store = RedisSessionStore(redis_client, ttl_seconds=7200)
    assert run(store.load("923001234567")) == Session(phone="923001234567")
    assert "could not be read" in caplog.text


def test_redis_lock_is_released_after_use(redis_client):
    store = RedisSessionStore(redis_client, ttl_seconds=7200)

    async def main():
        async with store.lock("923001"):
            assert await redis_client.exists("munshi:lock:923001")
        assert not await redis_client.exists("munshi:lock:923001")

    run(main())


@pytest.mark.parametrize("call", ["load", "save", "is_repeat"])
def test_redis_down_raises_session_error_naming_the_setting(call):
    store = RedisSessionStore(BrokenRedis(), ttl_seconds=7200)
    argument = sample_session() if call == "save" else "923001234567"
    with pytest.raises(SessionError, match="REDIS_URL"):
        run(getattr(store, call)(argument))


def test_redis_down_while_locking_raises_session_error():
    store = RedisSessionStore(BrokenRedis(), ttl_seconds=7200)

    async def main():
        async with store.lock("923001"):
            pass

    with pytest.raises(SessionError, match="REDIS_URL"):
        run(main())


# Memory specifics


def test_memory_session_expires_after_the_ttl():
    store = InMemorySessionStore(ttl_seconds=0)
    run(store.save(sample_session()))
    assert run(store.load("923001234567")).cart == []


# The session itself


def test_history_keeps_only_the_latest_turns():
    session = Session(phone="1")
    for n in range(MAX_HISTORY_TURNS + 5):
        session.remember(Speaker.CUSTOMER, f"message {n}")
    assert len(session.history) == MAX_HISTORY_TURNS
    assert session.history[-1].text == f"message {MAX_HISTORY_TURNS + 4}"
    assert session.history[0].text == "message 5"


def test_long_message_is_cut_in_the_history():
    session = Session(phone="1")
    session.remember(Speaker.BOT, "x" * (MAX_TURN_CHARS * 3))
    assert len(session.history[0].text) == MAX_TURN_CHARS
    assert session.history[0].text.endswith("...")
