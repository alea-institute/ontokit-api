"""A failed or abandoned index is rebuilt by ordinary reads, on real PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from rdflib import Graph
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.ontology_index import OntologyIndexStatus
from ontokit.models.project import Project
from ontokit.services.indexed_ontology import IndexedOntologyService
from ontokit.services.ontology_index import OntologyIndexService


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncGenerator[UUID, None]:
    pid = uuid4()
    real_db_session.add(Project(id=pid, name="Index", owner_id="owner", source_file_path="o.ttl"))
    await real_db_session.commit()
    yield pid
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == pid))
    await real_db_session.commit()


async def _read(
    db: AsyncSession, project_id: UUID, monkeypatch: pytest.MonkeyPatch, reads: int = 1
) -> AsyncMock:
    """Read the class count, as the web client's tree does; return the job queue."""
    pool = AsyncMock()
    monkeypatch.setattr("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=pool))
    for _ in range(reads):
        async with AsyncSession(db.bind, expire_on_commit=False) as session:
            await IndexedOntologyService(AsyncMock(), session).get_class_count(project_id)
    return pool


async def _set_status(db: AsyncSession, project_id: UUID, status: str, age: timedelta) -> None:
    db.add(
        OntologyIndexStatus(
            project_id=project_id, branch="main", status=status, updated_at=datetime.now(UTC) - age
        )
    )
    await db.commit()


@pytest.mark.parametrize("status", ["failed", "indexing"])
async def test_reads_queue_one_rebuild_of_a_dead_index(
    real_db_session: AsyncSession, project_id: UUID, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    await _set_status(real_db_session, project_id, status, timedelta(hours=1))

    pool = await _read(real_db_session, project_id, monkeypatch, reads=3)

    pool.enqueue_job.assert_awaited_once_with(
        "run_ontology_index_task", str(project_id), "main", None
    )
    # The queued rebuild must be able to take the index.
    index = OntologyIndexService(real_db_session)
    assert await index.full_reindex(project_id, "main", Graph(), "abc") == 0
    assert await index.is_index_ready(project_id, "main")


@pytest.mark.parametrize("status", ["failed", "indexing", "ready"])
async def test_reads_leave_a_recent_or_ready_index_alone(
    real_db_session: AsyncSession, project_id: UUID, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    age = timedelta(hours=1) if status == "ready" else timedelta(minutes=1)
    await _set_status(real_db_session, project_id, status, age)

    pool = await _read(real_db_session, project_id, monkeypatch)

    pool.enqueue_job.assert_not_awaited()
