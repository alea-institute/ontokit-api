"""Clearing embeddings wins over a queued or running job: real PostgreSQL, real Git."""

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
from ontokit.models.embedding import EmbeddingJob, EntityEmbedding, ProjectEmbeddingConfig
from ontokit.models.project import Project
from ontokit.services import embedding_service, ontology
from ontokit.services.embedding_service import EmbeddingService

PREFIX = """@prefix : <http://example.org/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
"""
# Two batches of 64.
SOURCE = (PREFIX + "".join(f":C{n} a owl:Class .\n" for n in range(100))).encode()


class FakeProvider:
    provider_name = "local"
    dimensions = 3
    during_batch: Callable[[], Awaitable[object]] | None = None
    batches = 0

    def __init__(self, _provider: str, model: str, _key: str | None = None) -> None:
        self.model_id = model

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        FakeProvider.batches += 1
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
    monkeypatch.setattr(FakeProvider, "batches", 0)
    monkeypatch.setattr(ontology, "get_ontology_service", lambda *_: ontology.OntologyService())
    monkeypatch.setattr("ontokit.services.storage.get_storage_service", MagicMock())
    pid = uuid4()
    real_db_session.add(Project(id=pid, name="Clear", owner_id="owner", source_file_path="o.ttl"))
    await real_db_session.flush()
    real_db_session.add(
        ProjectEmbeddingConfig(project_id=pid, provider="local", model_name="old", dimensions=3)
    )
    await real_db_session.commit()
    BareGitRepositoryService().initialize_repository(pid, SOURCE, "o.ttl")
    yield pid
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == pid))
    await real_db_session.commit()


async def _vectors(db: AsyncSession, project_id: UUID) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(EntityEmbedding)
        .where(EntityEmbedding.project_id == project_id)
    )
    return count or 0


async def _job(db: AsyncSession, job_id: UUID) -> tuple[str, str | None]:
    row = (
        await db.execute(
            select(EmbeddingJob.status, EmbeddingJob.error_message).where(EmbeddingJob.id == job_id)
        )
    ).one()
    return row.status, row.error_message


async def test_queued_job_does_not_undo_the_clear(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    job_id = uuid4()
    real_db_session.add(EmbeddingJob(id=job_id, project_id=project_id, branch="main"))
    await real_db_session.commit()

    await EmbeddingService(real_db_session).clear_embeddings(project_id)
    async with AsyncSession(real_db_session.bind, expire_on_commit=False) as worker_db:
        assert not await EmbeddingService(worker_db).embed_project(project_id, "main", job_id)

    assert await _vectors(real_db_session, project_id) == 0
    assert FakeProvider.batches == 0


async def test_running_job_stops_before_its_next_batch_and_says_why(
    real_db_session: AsyncSession, project_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def owner_clears() -> None:
        async with AsyncSession(real_db_session.bind, expire_on_commit=False) as other:
            await EmbeddingService(other).clear_embeddings(project_id)

    monkeypatch.setattr(FakeProvider, "during_batch", staticmethod(owner_clears))
    job_id = uuid4()

    with pytest.raises(RuntimeError, match="embeddings were cleared"):
        await EmbeddingService(real_db_session).embed_project(project_id, "main", job_id)

    assert FakeProvider.batches == 1
    assert await _vectors(real_db_session, project_id) == 0
    assert await _job(real_db_session, job_id) == (
        "failed",
        "The embeddings were cleared before this job finished",
    )


async def test_clear_during_publication_removes_what_the_job_publishes(
    real_db_session: AsyncSession, project_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clear starts after the job has deleted the old vectors, before it commits."""
    activation = embedding_service._staged_snapshot_activation
    clearing: list[asyncio.Task[None]] = []
    service = EmbeddingService(real_db_session)
    await service.embed_project(project_id, "main", uuid4())

    async def clear() -> None:
        async with AsyncSession(real_db_session.bind, expire_on_commit=False) as other:
            await EmbeddingService(other).clear_embeddings(project_id)

    def start_clear(job_id: UUID) -> object:
        clearing.append(asyncio.create_task(clear()))
        return activation(job_id)

    execute = real_db_session.execute

    async def slow_execute(*args: object, **kwargs: object) -> object:
        result = await execute(*args, **kwargs)  # type: ignore[arg-type]
        if clearing and not clearing[0].done():
            await asyncio.sleep(0.2)  # let the clear reach the locked rows
        return result

    monkeypatch.setattr(embedding_service, "_staged_snapshot_activation", start_clear)
    monkeypatch.setattr(real_db_session, "execute", slow_execute)

    assert await service.embed_project(project_id, "main", uuid4())
    await asyncio.wait_for(clearing[0], 5)

    assert await _vectors(real_db_session, project_id) == 0
