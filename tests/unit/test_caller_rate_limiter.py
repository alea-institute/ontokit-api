"""Tests for the shared per-caller Redis limiter."""

from __future__ import annotations

from unittest.mock import AsyncMock

from redis.exceptions import ConnectionError as RedisConnectionError

from ontokit.services.caller_rate_limiter import (
    LimiterOutcome,
    caller_key,
    check_caller_limit,
)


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
