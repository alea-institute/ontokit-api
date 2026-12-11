"""The caller limiter's Lua window script against a real Redis."""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
import redis.asyncio as aioredis

from ontokit.services.caller_rate_limiter import LimiterOutcome, check_caller_limit
from tests.integration.conftest import needs_redis

pytestmark = [pytest.mark.integration, needs_redis]


@pytest.mark.asyncio
async def test_window_counts_per_user_and_sets_ttl() -> None:
    client = aioredis.from_url(os.environ["REDIS_URL"])
    scope = f"test-{uuid4().hex}"
    try:
        outcomes = [
            (await check_caller_limit(client, scope, "a", limit=2, window_seconds=30)).outcome
            for _ in range(3)
        ]
        assert outcomes == [
            LimiterOutcome.ALLOWED,
            LimiterOutcome.ALLOWED,
            LimiterOutcome.OVER_LIMIT,
        ]
        other = await check_caller_limit(client, scope, "b", limit=2, window_seconds=30)
        assert other.outcome is LimiterOutcome.ALLOWED
        assert 0 < await client.ttl(f"ratelimit:caller:{scope}:a") <= 30
    finally:
        await client.delete(f"ratelimit:caller:{scope}:a", f"ratelimit:caller:{scope}:b")
        await client.aclose()
