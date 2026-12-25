"""A read rebuilds a search index whose last build failed or was cut off."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from arq.connections import ArqRedis, RedisSettings, create_pool
from arq.worker import Worker, func
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.ontology_index import OntologyIndexStatus
from ontokit.models.project import Project
from ontokit.services.indexed_ontology import IndexedOntologyService

from .conftest import needs_db, needs_redis

pytestmark = [needs_db, needs_redis]


@pytest_asyncio.fixture
async def pool(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[ArqRedis, None]:
    settings = RedisSettings.from_dsn(os.environ["REDIS_URL"])
    redis = await create_pool(settings, default_queue_name=f"test:{uuid4()}")
    monkeypatch.setattr("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=redis))
    yield redis
    await redis.aclose()


async def _read_with(db: AsyncSession, status: str, updated_at: datetime | None) -> UUID:
    project_id = uuid4()
    db.add(Project(id=project_id, name="Index", owner_id="owner", is_public=False))
    await db.flush()
    db.add(
        OntologyIndexStatus(
            project_id=project_id, branch="main", status=status, updated_at=updated_at
        )
    )
    await db.flush()
    await _read(db, project_id)
    return project_id


async def _read(db: AsyncSession, project_id: UUID) -> None:
    await IndexedOntologyService(AsyncMock(), db).get_root_tree_nodes(project_id)


@pytest.mark.parametrize(
    ("status", "age", "rebuilds"),
    [
        ("failed", timedelta(0), True),
        ("indexing", timedelta(minutes=11), True),
        ("indexing", timedelta(minutes=1), False),
        ("ready", timedelta(days=1), False),
    ],
)
async def test_read_rebuilds_an_index_that_never_finished(
    real_db_session: AsyncSession, pool: ArqRedis, status: str, age: timedelta, rebuilds: bool
) -> None:
    project_id = await _read_with(real_db_session, status, datetime.now(UTC) - age)

    jobs = [(job.function, job.args) for job in await pool.queued_jobs()]
    expected = ("run_ontology_index_task", (str(project_id), "main", None))
    assert jobs == ([expected] if rebuilds else [])


async def test_reads_do_not_repeat_a_build_that_keeps_failing(
    real_db_session: AsyncSession, pool: ArqRedis
) -> None:
    project_id = await _read_with(real_db_session, "failed", datetime.now(UTC))
    await _read(real_db_session, project_id)
    assert len(await pool.queued_jobs()) == 1

    async def run_ontology_index_task(_ctx: object, *_args: object) -> None:
        raise ValueError("broken ontology")

    worker = Worker(
        functions=[func(run_ontology_index_task, name="run_ontology_index_task")],  # type: ignore[arg-type]
        redis_pool=pool,
        queue_name=pool.default_queue_name,
        burst=True,
        poll_delay=0.01,
        handle_signals=False,
    )
    await worker.main()
    assert worker.jobs_failed == 1

    await _read(real_db_session, project_id)

    assert await pool.queued_jobs() == []
