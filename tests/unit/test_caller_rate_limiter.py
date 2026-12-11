"""Tests for the shared per-caller Redis limiter."""

from __future__ import annotations

import asyncio
import socket
import time
from collections.abc import Iterator
from unittest.mock import AsyncMock

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from ontokit.core.config import settings
from ontokit.services import caller_rate_limiter
from ontokit.services.caller_rate_limiter import (
    LimiterOutcome,
    caller_key,
    check_caller_limit,
    close_limiter_redis,
    get_limiter_redis,
)


@pytest.fixture(autouse=True)
def _fresh_limiter_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(caller_rate_limiter, "_client", None)
    monkeypatch.setattr(caller_rate_limiter, "_client_loop", None)
    monkeypatch.setattr(caller_rate_limiter, "_outage_until", 0.0)
    yield


def _closed_port() -> int:
    """A local port with nothing listening, so connecting is refused at once."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_key_is_scoped_by_route_and_user() -> None:
    assert caller_key("user_search", "u1") == "ratelimit:caller:user_search:u1"
    assert caller_key("user_search", "u1") != caller_key("user_search", "u2")
    assert caller_key("user_search", "u1") != caller_key("other", "u1")


async def test_within_limit_is_allowed() -> None:
    redis = AsyncMock()
    redis.eval.return_value = [3, 50]
    decision = await check_caller_limit(redis, "s", "u", limit=3)
    assert decision.outcome is LimiterOutcome.ALLOWED
    args = redis.eval.await_args.args
    assert args[1] == 1 and args[2] == "ratelimit:caller:s:u" and args[3] == 60


async def test_over_limit_reports_retry_after() -> None:
    redis = AsyncMock()
    redis.eval.return_value = [4, 17]
    decision = await check_caller_limit(redis, "s", "u", limit=3)
    assert decision.outcome is LimiterOutcome.OVER_LIMIT
    assert decision.retry_after == 17


async def test_retry_after_is_at_least_one_second() -> None:
    redis = AsyncMock()
    redis.eval.return_value = [9, -1]
    decision = await check_caller_limit(redis, "s", "u", limit=3)
    assert decision.retry_after == 1


async def test_missing_client_is_unavailable() -> None:
    decision = await check_caller_limit(None, "s", "u", limit=3)
    assert decision.outcome is LimiterOutcome.UNAVAILABLE


async def test_redis_error_is_unavailable() -> None:
    redis = AsyncMock()
    redis.eval.side_effect = RedisConnectionError("down")
    decision = await check_caller_limit(redis, "s", "u", limit=3)
    assert decision.outcome is LimiterOutcome.UNAVAILABLE


def test_client_is_reused_on_one_loop_and_replaced_on_another() -> None:
    """A client cached on a finished loop must not serve the next one."""

    async def two_calls() -> tuple[object, object]:
        return await get_limiter_redis(), await get_limiter_redis()

    first, again = asyncio.run(two_calls())
    assert first is not None and first is again
    (second, _) = asyncio.run(two_calls())
    assert second is not None and second is not first


@pytest.mark.parametrize("server", ["refused", "silent"])
async def test_unreachable_redis_fails_open_fast_then_backs_off(
    monkeypatch: pytest.MonkeyPatch, server: str
) -> None:
    """One bounded attempt, not ARQ's five retries of a second each."""
    with socket.socket() as silent:
        if server == "silent":
            # Accepts the TCP handshake but never answers, like a hung Redis.
            silent.bind(("127.0.0.1", 0))
            silent.listen()
            port = int(silent.getsockname()[1])
        else:
            port = _closed_port()
        monkeypatch.setattr(settings, "redis_url", f"redis://127.0.0.1:{port}/0")
        client = await get_limiter_redis()
        start = time.monotonic()
        decision = await check_caller_limit(client, "s", "u", limit=3)
        elapsed = time.monotonic() - start
    assert decision.outcome is LimiterOutcome.UNAVAILABLE
    assert elapsed < 2 * caller_rate_limiter.REDIS_TIMEOUT_SECONDS
    # The outage is remembered: later requests skip Redis entirely.
    assert await get_limiter_redis() is None
    later = time.monotonic() + caller_rate_limiter.OUTAGE_BACKOFF_SECONDS + 1
    monkeypatch.setattr(caller_rate_limiter.time, "monotonic", lambda: later)
    assert await get_limiter_redis() is client
    await close_limiter_redis()


async def test_errors_from_other_clients_do_not_start_the_backoff() -> None:
    redis = AsyncMock()
    redis.eval.side_effect = RedisConnectionError("down")
    await check_caller_limit(redis, "s", "u", limit=3)
    assert await get_limiter_redis() is not None
    await close_limiter_redis()


async def test_malformed_redis_url_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """A configuration error must surface, not read as a Redis outage."""
    monkeypatch.setattr(settings, "redis_url", "not-a-redis-url")
    with pytest.raises(ValueError):
        await get_limiter_redis()


async def test_close_releases_the_client() -> None:
    client = await get_limiter_redis()
    await close_limiter_redis()
    assert caller_rate_limiter._client is None
    assert await get_limiter_redis() is not client
    await close_limiter_redis()
