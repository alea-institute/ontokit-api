"""Shared per-caller rate limiter (Redis, keyed by user ID).

The slowapi limiter in ``ontokit.main`` counts in process memory and keys on the
proxy address, so one busy caller behind the proxy shares a budget with everyone
and each worker counts separately. This limiter counts in Redis, one fixed
window per ``(scope, user)``, so every worker enforces the same budget and each
signed-in caller has their own.

A route picks a ``scope`` (for example ``user_search``), a limit, and a window.
When Redis is unreachable the limiter reports ``UNAVAILABLE`` and the route
decides: routes that sit behind authorization and cannot change state fail open.

``get_limiter_redis`` owns the limiter's Redis client. It keeps one client per
event loop, because a client's connections belong to the loop that opened them,
and it gives up fast: a short connect timeout, no retries, and after a failure
it skips Redis for ``OUTAGE_BACKOFF_SECONDS`` instead of stalling every request.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, cast

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from ontokit.core.config import settings

logger = logging.getLogger(__name__)

__all__ = [
    "CallerLimitDecision",
    "CallerLimiterRedis",
    "LimiterOutcome",
    "caller_key",
    "check_caller_limit",
    "close_limiter_redis",
    "get_limiter_redis",
]

# A healthy Redis answers in milliseconds; past this the limiter fails open.
REDIS_TIMEOUT_SECONDS = 0.5
# After a failure, skip Redis this long so an outage costs one timeout, not one
# per request.
OUTAGE_BACKOFF_SECONDS = 30.0

_REDIS_INFRA_ERRORS = (RedisError, ConnectionError, TimeoutError, OSError)

# Increments and sets the expiry in one step, so a crash between the two calls
# cannot leave a counter that never resets. Returns {count, ttl}.
_WINDOW_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 or redis.call('TTL', KEYS[1]) < 0 then
  redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
return {count, redis.call('TTL', KEYS[1])}
"""


class CallerLimiterRedis(Protocol):
    """The slice of an async Redis client this limiter uses."""

    async def eval(self, script: str, numkeys: int, *keys_and_args: object) -> object: ...


class LimiterOutcome(StrEnum):
    ALLOWED = "allowed"
    OVER_LIMIT = "over_limit"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class CallerLimitDecision:
    outcome: LimiterOutcome
    retry_after: int = 0


def caller_key(scope: str, user_id: str) -> str:
    """Redis key for one caller's counter in one scope."""
    return f"ratelimit:caller:{scope}:{user_id}"


async def check_caller_limit(
    redis: CallerLimiterRedis | None,
    scope: str,
    user_id: str,
    *,
    limit: int,
    window_seconds: int = 60,
) -> CallerLimitDecision:
    """Count one call and report whether the caller is within ``limit``."""
    if redis is None:
        logger.warning("caller rate limiter has no Redis client scope=%s", scope)
        return CallerLimitDecision(LimiterOutcome.UNAVAILABLE)
    try:
        raw = await redis.eval(_WINDOW_SCRIPT, 1, caller_key(scope, user_id), window_seconds)
        count, ttl = int(raw[0]), int(raw[1])  # type: ignore[index]
    except _REDIS_INFRA_ERRORS as e:
        logger.warning("caller rate limiter unavailable scope=%s error=%r", scope, e)
        _note_outage(redis)
        return CallerLimitDecision(LimiterOutcome.UNAVAILABLE)
    if count > limit:
        return CallerLimitDecision(LimiterOutcome.OVER_LIMIT, retry_after=max(ttl, 1))
    return CallerLimitDecision(LimiterOutcome.ALLOWED)


_client: Redis | None = None
_client_loop: asyncio.AbstractEventLoop | None = None
_outage_until = 0.0


async def get_limiter_redis() -> CallerLimiterRedis | None:
    """Redis client for the caller limiter, or ``None`` during a recent outage.

    The client connects lazily, so an unreachable Redis shows up as an error from
    ``check_caller_limit``, which reports ``UNAVAILABLE`` and starts the backoff.
    A malformed ``REDIS_URL`` is a configuration error and raises.
    """
    global _client, _client_loop
    if time.monotonic() < _outage_until:
        return None
    loop = asyncio.get_running_loop()
    if _client is None or _client_loop is not loop:
        # A client made on another loop cannot serve this one, and closing it
        # needs that loop, which may be gone. Drop it and start a new one.
        _client = Redis.from_url(
            str(settings.redis_url),
            socket_connect_timeout=REDIS_TIMEOUT_SECONDS,
            socket_timeout=REDIS_TIMEOUT_SECONDS,
            retry=Retry(NoBackoff(), 0),
            retry_on_timeout=False,
            retry_on_error=[],
        )
        _client_loop = loop
    # redis-py's ``eval`` is typed for sync and async clients at once.
    return cast("CallerLimiterRedis", _client)


async def close_limiter_redis() -> None:
    """Close the limiter's client if it belongs to the running loop."""
    global _client, _client_loop, _outage_until
    client, loop = _client, _client_loop
    _client, _client_loop, _outage_until = None, None, 0.0
    if client is not None and loop is asyncio.get_running_loop():
        await client.aclose()


def _note_outage(redis: CallerLimiterRedis) -> None:
    global _outage_until
    if cast(object, redis) is _client:
        _outage_until = time.monotonic() + OUTAGE_BACKOFF_SECONDS
