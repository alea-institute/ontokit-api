"""Translation fan-out slots against a real Redis queue and a real ARQ worker."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from arq import create_pool, func
from arq.connections import ArqRedis
from arq.worker import Worker

from ontokit.core.redis import get_redis_settings
from ontokit.services.translation_jobs import (
    MAX_PENDING_TRANSLATIONS_PER_PROJECT,
    PENDING_COUNTER_TTL_SECONDS,
    TRANSLATION_ENTITY_MAX_TRIES,
    TranslationEnqueueError,
    TranslationTask,
    enqueue_translation_tasks,
    run_translation_entity_job,
)
from tests.integration.conftest import needs_redis

pytestmark = needs_redis


class _Database:
    """A session whose first query raises, or never returns."""

    def __init__(self, *, hang: bool) -> None:
        self.hang = hang

    async def scalar(self, _statement: object) -> object:
        if self.hang:
            await asyncio.sleep(60)
        raise RuntimeError("database unavailable")


@pytest_asyncio.fixture
async def pool() -> AsyncGenerator[ArqRedis, None]:
    queue = f"arq:test:{uuid4().hex}"
    client = await create_pool(get_redis_settings(), default_queue_name=queue)
    yield client
    await client.delete(queue)
    await client.aclose()


def _tasks(count: int) -> list[TranslationTask]:
    return [
        TranslationTask(
            f"https://example.test/{index}", "https://example.test/p", "Cat", "en", "fr", "fast"
        )
        for index in range(count)
    ]


async def _pending(pool: ArqRedis, project_id: UUID) -> int:
    return int(await pool.get(f"translation:pending:{project_id}") or 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("hang", [False, True], ids=["raises", "times-out"])
async def test_failed_jobs_give_their_slots_back(pool: ArqRedis, hang: bool) -> None:
    project_id = uuid4()
    await enqueue_translation_tasks(pool, pool, project_id, "main", "actor", _tasks(3))
    assert await _pending(pool, project_id) == 3

    async def run_translation_entity_task(ctx: dict[str, Any], *args: Any) -> dict[str, Any]:
        return await run_translation_entity_job({**ctx, "db": _Database(hang=hang)}, *args)

    worker = Worker(
        functions=[
            func(
                run_translation_entity_task,
                name="run_translation_entity_task",
                max_tries=TRANSLATION_ENTITY_MAX_TRIES,
            )
        ],
        redis_pool=pool,
        queue_name=pool.default_queue_name,
        burst=True,
        poll_delay=0.05,
        job_timeout=0.3,
        handle_signals=False,
    )
    await worker.main()

    # ARQ ran each job once: a failure is final, not the first of five tries.
    assert (worker.jobs_failed, worker.jobs_retried) == (3, 0)
    assert await _pending(pool, project_id) == 0
    assert 0 < await pool.ttl(f"translation:pending:{project_id}") <= PENDING_COUNTER_TTL_SECONDS
    await worker.close()


@pytest.mark.asyncio
async def test_counter_leaked_before_the_expiry_existed_ages_out(pool: ArqRedis) -> None:
    project_id = uuid4()
    key = f"translation:pending:{project_id}"
    await pool.set(key, MAX_PENDING_TRANSLATIONS_PER_PROJECT)

    with pytest.raises(TranslationEnqueueError, match="fan-out cap"):
        await enqueue_translation_tasks(pool, pool, project_id, "main", "actor", _tasks(1))
    first = await pool.ttl(key)
    assert 0 < first <= PENDING_COUNTER_TTL_SECONDS

    await pool.expire(key, 60)
    with pytest.raises(TranslationEnqueueError, match="fan-out cap"):
        await enqueue_translation_tasks(pool, pool, project_id, "main", "actor", _tasks(1))
    assert await pool.ttl(key) <= 60  # a refused batch never renews the block
    await pool.delete(key)
