"""Clearing embeddings wins over a job: real PostgreSQL, real Git, fake provider."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.config import settings
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.embedding import EmbeddingJob, EntityEmbedding
from ontokit.models.project import Project
from ontokit.services import embedding_service, ontology
from ontokit.services.embedding_service import EmbeddingService

# More than one batch of 64.
SOURCE = "@prefix : <http://example.org/> .\n@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
SOURCE += "".join(f":C{i} a owl:Class .\n" for i in range(70))


class FakeProvider:
    provider_name = "local"
    model_id = "fake"
    dimensions = 3
    calls = 0
    during_batch: Callable[[], Awaitable[object]] | None = None

    def __init__(self, *_args: object) -> None: ...

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        FakeProvider.calls += 1
        if FakeProvider.during_batch is not None:
            await FakeProvider.during_batch()
        return [[1.0, 0.0, 0.0] for _ in texts]


@pytest_asyncio.fixture
async def project_id(
    real_db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[UUID, None]:
    monkeypatch.setattr(settings, "git_repos_base_path", str(tmp_path))
    monkeypatch.setattr(embedding_service, "get_embedding_provider", FakeProvider)
    monkeypatch.setattr(FakeProvider, "during_batch", None)
    monkeypatch.setattr(FakeProvider, "calls", 0)
    monkeypatch.setattr(ontology, "get_ontology_service", lambda *_: ontology.OntologyService())
    monkeypatch.setattr("ontokit.services.storage.get_storage_service", MagicMock())
    pid = uuid4()
    real_db_session.add(Project(id=pid, name="Clear", owner_id="owner", source_file_path="o.ttl"))
    await real_db_session.commit()
    BareGitRepositoryService().initialize_repository(pid, SOURCE.encode(), "o.ttl")
    yield pid
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == pid))
    await real_db_session.commit()


async def _queue_job(db: AsyncSession, project_id: UUID) -> UUID:
    job = EmbeddingJob(id=uuid4(), project_id=project_id, branch="main", status="pending")
    db.add(job)
    await db.commit()
    return job.id


async def _clear(db: AsyncSession, project_id: UUID) -> None:
    async with AsyncSession(db.bind, expire_on_commit=False) as other:
        await EmbeddingService(other).clear_embeddings(project_id)


async def _vectors(db: AsyncSession, project_id: UUID) -> int:
    query = select(func.count()).where(EntityEmbedding.project_id == project_id)
    return (await db.scalar(query)) or 0


@pytest.mark.parametrize("clears", [1, 2])
async def test_clearing_cancels_a_queued_job(
    real_db_session: AsyncSession, project_id: UUID, clears: int
) -> None:
    job_id = await _queue_job(real_db_session, project_id)
    for _ in range(clears):
        await _clear(real_db_session, project_id)

    async with AsyncSession(real_db_session.bind, expire_on_commit=False) as worker:
        assert not await EmbeddingService(worker).embed_project(project_id, "main", job_id)

    assert (FakeProvider.calls, await _vectors(real_db_session, project_id)) == (0, 0)
    # The slot is free, and a new generation works.
    job_id = await _queue_job(real_db_session, project_id)
    async with AsyncSession(real_db_session.bind, expire_on_commit=False) as worker:
        assert await EmbeddingService(worker).embed_project(project_id, "main", job_id)
    assert await _vectors(real_db_session, project_id) == 70


async def test_clearing_stops_a_running_job_before_its_next_paid_call(
    real_db_session: AsyncSession, project_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = await _queue_job(real_db_session, project_id)
    monkeypatch.setattr(
        FakeProvider, "during_batch", staticmethod(lambda: _clear(real_db_session, project_id))
    )

    async with AsyncSession(real_db_session.bind, expire_on_commit=False) as worker:
        with pytest.raises(RuntimeError, match="embeddings were cleared"):
            await EmbeddingService(worker).embed_project(project_id, "main", job_id)

    assert (FakeProvider.calls, await _vectors(real_db_session, project_id)) == (1, 0)


async def test_clearing_while_a_job_publishes_removes_what_it_published(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    """The clear starts between the job's insert of its vectors and its commit."""
    async with AsyncSession(real_db_session.bind, expire_on_commit=False) as worker:
        # Vectors from an earlier run, which both sides delete.
        assert await EmbeddingService(worker).embed_project(project_id, "main", uuid4())
    job_id = await _queue_job(real_db_session, project_id)

    clearing: list[asyncio.Task[None]] = []
    async with AsyncSession(real_db_session.bind, expire_on_commit=False) as worker:
        real_execute = worker.execute

        async def execute(statement: object, *args: object, **kwargs: object) -> object:
            result = await real_execute(statement, *args, **kwargs)  # type: ignore[call-overload]
            if "INSERT INTO entity_embeddings" in str(statement):
                clearing.append(asyncio.create_task(_clear(real_db_session, project_id)))
                await asyncio.sleep(0.3)  # until it waits on the job's locks
            return result

        worker.execute = execute  # type: ignore[method-assign, assignment]
        assert await EmbeddingService(worker).embed_project(project_id, "main", job_id)
    await clearing[0]

    assert await _vectors(real_db_session, project_id) == 0
