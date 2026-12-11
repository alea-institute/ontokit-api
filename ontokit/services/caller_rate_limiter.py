"""Shared per-caller rate limiter (Redis, keyed by user ID).

The slowapi limiter in ``ontokit.main`` counts in process memory and keys on the
proxy address, so one busy caller behind the proxy shares a budget with everyone
and each worker counts separately. This limiter counts in Redis, one fixed
window per ``(scope, user)``, so every worker enforces the same budget and each
signed-in caller has their own.

A route picks a ``scope`` (for example ``user_search``), a limit, and a window.
When Redis is unreachable the limiter reports ``UNAVAILABLE`` and the route
decides: routes that sit behind authorization and cannot change state fail open.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

__all__ = [
    "CallerLimitDecision",
    "CallerLimiterRedis",
    "LimiterOutcome",
    "caller_key",
    "check_caller_limit",
]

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
        return CallerLimitDecision(LimiterOutcome.UNAVAILABLE)
    if count > limit:
        return CallerLimitDecision(LimiterOutcome.OVER_LIMIT, retry_after=max(ttl, 1))
    return CallerLimitDecision(LimiterOutcome.ALLOWED)
