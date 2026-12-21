"""Where sessions live between messages: Redis, or process memory when no Redis is configured.

Also remembers which message ids have been handled, since Meta sometimes delivers a message twice,
and keeps one customer's messages from being handled at the same time, so two quick messages
cannot both change the same cart and lose one change.
"""

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Protocol

import redis.asyncio as redis
from pydantic import ValidationError
from redis.exceptions import LockError, RedisError

from app.config import get_settings
from app.models.session import Session

logger = logging.getLogger(__name__)

KEY_PREFIX = "munshi"
# Meta retries an unacknowledged event for a while, so handled ids are kept for a day.
SEEN_SECONDS = 24 * 3600
# Longest one message may hold its customer's lock: two model calls with retries, and the sheet,
# or for a YES, waiting for the stock lock and placing the order.
LOCK_SECONDS = 180
# How long a customer's next message waits for the previous one to finish.
LOCK_WAIT_SECONDS = 60
STOCK_LOCK_KEY = f"{KEY_PREFIX}:lock:stock"
# Longest one order may hold the stock lock: opening the orders tab the first time, a fresh read of
# the menu (retried once), and three writes, each with a 15 second timeout.
STOCK_LOCK_SECONDS = 180
# How long an order waits for the order before it to finish taking its stock.
STOCK_LOCK_WAIT_SECONDS = 30
REDIS_TIMEOUT_SECONDS = 5.0


class SessionError(Exception):
    """The session store could not be reached or used. The message says what went wrong."""


class SessionStore(Protocol):
    async def load(self, phone: str) -> Session: ...

    async def save(self, session: Session) -> None: ...

    def lock(self, phone: str): ...

    def stock_lock(self): ...

    async def is_repeat(self, message_id: str) -> bool: ...

    async def claim(self, key: str, seconds: float) -> bool: ...


class RedisSessionStore:
    def __init__(self, client: redis.Redis, ttl_seconds: float) -> None:
        self._client = client
        self._ttl = int(ttl_seconds)

    async def load(self, phone: str) -> Session:
        """The customer's session, or a new one if there is none or it has expired."""
        try:
            raw = await self._client.get(_session_key(phone))
        except RedisError as exc:
            raise SessionError(_describe(exc)) from exc
        if raw is None:
            return Session(phone=phone)
        try:
            return Session.model_validate_json(raw)
        except ValidationError as exc:
            # Saved by an older version of the code, or damaged. Starting over beats failing every message.
            logger.warning("Stored session for %s could not be read, starting a new one: %s", phone, exc)
            return Session(phone=phone)

    async def save(self, session: Session) -> None:
        """Store the session. Each save restarts its expiry time."""
        try:
            await self._client.set(_session_key(session.phone), session.model_dump_json(), ex=self._ttl)
        except RedisError as exc:
            raise SessionError(_describe(exc)) from exc

    def lock(self, phone: str):
        """Hold the customer's lock while their message is handled. Works across workers."""
        return self._hold(
            f"{KEY_PREFIX}:lock:{phone}", LOCK_SECONDS, LOCK_WAIT_SECONDS, f"the previous message from {phone} to finish"
        )

    def stock_lock(self):
        """Hold the one stock lock while an order takes its stock, so orders confirmed at the same
        moment take it one after the other. Works across workers."""
        return self._hold(STOCK_LOCK_KEY, STOCK_LOCK_SECONDS, STOCK_LOCK_WAIT_SECONDS, "another order to finish taking its stock")

    @asynccontextmanager
    async def _hold(self, key: str, seconds: int, wait_seconds: int, waiting_for: str) -> AsyncIterator[None]:
        lock = self._client.lock(key, timeout=seconds, blocking_timeout=wait_seconds)
        try:
            acquired = await lock.acquire()
        except RedisError as exc:
            raise SessionError(_describe(exc)) from exc
        if not acquired:
            raise SessionError(f"Waited {wait_seconds} seconds for {waiting_for}")
        try:
            yield
        finally:
            try:
                await lock.release()
            except (LockError, RedisError) as exc:
                # The lock ran out before the work finished. It frees itself, so nothing is stuck.
                logger.warning("Could not release the lock %s: %r", key, exc)

    async def is_repeat(self, message_id: str) -> bool:
        """Record message_id as handled. True if it had been handled already."""
        try:
            first_time = await self._client.set(f"{KEY_PREFIX}:seen:{message_id}", 1, nx=True, ex=SEEN_SECONDS)
        except RedisError as exc:
            raise SessionError(_describe(exc)) from exc
        return not first_time

    async def claim(self, key: str, seconds: float) -> bool:
        """True if key was not claimed in the last seconds, and claim it. For doing something at most
        once in a while, such as telling the restaurant about the same customer."""
        try:
            first_time = await self._client.set(f"{KEY_PREFIX}:claim:{key}", 1, nx=True, ex=max(1, int(seconds)))
        except RedisError as exc:
            raise SessionError(_describe(exc)) from exc
        return bool(first_time)


class InMemorySessionStore:
    """Keeps sessions in process memory: lost on restart and not shared between workers.

    For tests, and for development without Redis.
    """

    def __init__(self, ttl_seconds: float, max_seen: int = 1000) -> None:
        self._ttl = ttl_seconds
        self._sessions: dict[str, tuple[str, float]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._stock_lock = asyncio.Lock()
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._max_seen = max_seen
        self._claims: dict[str, float] = {}

    async def load(self, phone: str) -> Session:
        stored = self._sessions.get(phone)
        if stored is None or stored[1] < time.monotonic():
            return Session(phone=phone)
        return Session.model_validate_json(stored[0])

    async def save(self, session: Session) -> None:
        # Stored as JSON, like Redis, so a loaded session is a copy and never the caller's object.
        self._sessions[session.phone] = (session.model_dump_json(), time.monotonic() + self._ttl)

    @asynccontextmanager
    async def lock(self, phone: str) -> AsyncIterator[None]:
        async with self._locks.setdefault(phone, asyncio.Lock()):
            yield

    @asynccontextmanager
    async def stock_lock(self) -> AsyncIterator[None]:
        async with self._stock_lock:
            yield

    async def is_repeat(self, message_id: str) -> bool:
        if message_id in self._seen:
            return True
        self._seen[message_id] = None
        if len(self._seen) > self._max_seen:
            self._seen.popitem(last=False)
        return False

    async def claim(self, key: str, seconds: float) -> bool:
        now = time.monotonic()
        if self._claims.get(key, 0.0) > now:
            return False
        self._claims = {k: until for k, until in self._claims.items() if until > now}
        self._claims[key] = now + seconds
        return True


def _session_key(phone: str) -> str:
    return f"{KEY_PREFIX}:session:{phone}"


def _describe(exc: RedisError) -> str:
    return f"Redis error ({type(exc).__name__}): {exc}. Check that Redis is running and REDIS_URL in .env points to it."


@lru_cache
def get_session_store() -> SessionStore:
    settings = get_settings()
    if not settings.redis_url:
        logger.warning(
            "REDIS_URL is not set, so carts are kept in process memory: they are lost on restart and not "
            "shared between workers. Fine for development, not for real customers."
        )
        return InMemorySessionStore(settings.session_ttl_seconds)
    client = redis.from_url(
        settings.redis_url,
        socket_timeout=REDIS_TIMEOUT_SECONDS,
        socket_connect_timeout=REDIS_TIMEOUT_SECONDS,
    )
    return RedisSessionStore(client, settings.session_ttl_seconds)
