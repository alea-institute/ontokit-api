"""A failed normalization job reads as failed: real ARQ worker, real Redis queue."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from arq import create_pool, func
from arq.worker import Worker

from ontokit.api.routes import normalization as routes
from ontokit.core.auth import CurrentUser
from ontokit.core.constants import NORMALIZATION_UPDATES_CHANNEL
from ontokit.core.redis import get_redis_settings
from ontokit.worker import run_normalization_task


async def _run_job(db: AsyncMock) -> tuple[routes.JobStatusResponse, list[dict[str, Any]]]:
    """Queue one job, let a worker finish it, and read its status and events."""
    project_id, queue = uuid4(), f"test:{uuid4()}"
    pool = await create_pool(get_redis_settings(), default_queue_name=queue)
    events = pool.pubsub()
    await events.subscribe(NORMALIZATION_UPDATES_CHANNEL)

    async def set_db(ctx: dict[Any, Any]) -> None:
        ctx["db"] = db

    worker = Worker(
        functions=[func(run_normalization_task, timeout=0.5)],
        redis_pool=pool,
        queue_name=queue,
        burst=True,
        handle_signals=False,
        on_job_start=set_db,
        poll_delay=0.05,
    )
    try:
        job = await pool.enqueue_job("run_normalization_task", str(project_id))
        assert job is not None
        await worker.main()
        with patch.object(routes, "get_arq_pool", AsyncMock(return_value=pool)):
            response = await routes.get_job_status(
                project_id, job.job_id, AsyncMock(), CurrentUser(id="owner")
            )
        published = []
        while message := await events.get_message(timeout=0.2):
            if message["type"] == "message":
                published.append(json.loads(message["data"]))
        return response, [e for e in published if e["project_id"] == str(project_id)]
    finally:
        await events.aclose()  # type: ignore[no-untyped-call]
        await pool.delete(queue)
        await pool.aclose()


@pytest.mark.asyncio
@pytest.mark.usefixtures("real_redis")
async def test_job_that_reports_an_error_reads_as_failed() -> None:
    db = AsyncMock(execute=AsyncMock(side_effect=RuntimeError("storage is down")))

    response, events = await _run_job(db)

    assert (response.status, response.error) == ("failed", "storage is down")
    assert [event["type"] for event in events] == ["normalization_started", "normalization_failed"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("real_redis")
async def test_job_that_times_out_reads_as_failed_and_says_so() -> None:
    async def slow(*_args: Any) -> None:
        await asyncio.sleep(30)

    response, events = await _run_job(AsyncMock(execute=slow))

    assert response.status == "failed"
    assert response.error is not None and "ran out of time" in response.error
    assert [event["type"] for event in events] == ["normalization_started", "normalization_failed"]
