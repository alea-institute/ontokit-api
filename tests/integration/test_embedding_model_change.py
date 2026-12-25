"""A model change during generation wins: real PostgreSQL, real Git, fake provider."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.config import settings
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.embedding import EmbeddingJob, EntityEmbedding, ProjectEmbeddingConfig
from ontokit.models.project import Project
from ontokit.schemas.embeddings import EmbeddingConfigUpdate
from ontokit.services import embedding_service, ontology
from ontokit.services.embedding_service import EmbeddingService

SOURCE = b"""@prefix : <http://example.org/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
:Contract a owl:Class .
"""


class FakeProvider:
    provider_name = "local"
    dimensions = 3
    during_batch: Callable[[], Awaitable[object]] | None = None

    def __init__(self, _provider: str, model: str, _key: str | None = None) -> None:
        self.model_id = model

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        if FakeProvider.during_batch is not None:
            await FakeProvider.during_batch()
        return [[1.0, 0.0, 0.0] for _ in texts]

    async def embed_text(self, text: str) -> list[float]:
        return (await self.embed_batch([text]))[0]


@pytest_asyncio.fixture
async def project_id(
    real_db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[UUID, None]:
    monkeypatch.setattr(settings, "git_repos_base_path", str(tmp_path))
    monkeypatch.setattr(embedding_service, "get_embedding_provider", FakeProvider)
    monkeypatch.setattr(FakeProvider, "during_batch", None)
    monkeypatch.setattr(ontology, "get_ontology_service", lambda *_: ontology.OntologyService())
    monkeypatch.setattr("ontokit.services.storage.get_storage_service", MagicMock())
    pid = uuid4()
    real_db_session.add(Project(id=pid, name="Model", owner_id="owner", source_file_path="o.ttl"))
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


async def _models(db: AsyncSession, project_id: UUID) -> list[str]:
    rows = await db.scalars(
        select(EntityEmbedding.model_name).where(EntityEmbedding.project_id == project_id)
    )
    return list(rows)


@pytest.mark.asyncio
async def test_model_changed_during_generation_never_publishes_old_vectors(
    real_db_session: AsyncSession, project_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def owner_switches_model() -> None:
        async with AsyncSession(real_db_session.bind, expire_on_commit=False) as other:
            await EmbeddingService(other).update_config(
                project_id, EmbeddingConfigUpdate(model_name="new")
            )

    monkeypatch.setattr(FakeProvider, "during_batch", staticmethod(owner_switches_model))
    job_id = uuid4()
    service = EmbeddingService(real_db_session)

    with pytest.raises(RuntimeError, match="provider or model changed"):
        await service.embed_project(project_id, "main", job_id)

    assert await _models(real_db_session, project_id) == []
    job = await real_db_session.scalar(
        select(EmbeddingJob)
        .where(EmbeddingJob.id == job_id)
        .execution_options(populate_existing=True)
    )
    assert job is not None and job.status == "failed"

    monkeypatch.setattr(FakeProvider, "during_batch", None)
    assert await service.embed_project(project_id, "main", uuid4())
    assert await _models(real_db_session, project_id) == ["new"]


@pytest.mark.asyncio
async def test_model_changed_during_an_entity_refresh_uses_the_new_model(
    real_db_session: AsyncSession, project_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def owner_switches_model_once() -> None:
        monkeypatch.setattr(FakeProvider, "during_batch", None)
        async with AsyncSession(real_db_session.bind, expire_on_commit=False) as other:
            await EmbeddingService(other).update_config(
                project_id, EmbeddingConfigUpdate(model_name="new")
            )

    monkeypatch.setattr(FakeProvider, "during_batch", staticmethod(owner_switches_model_once))

    await EmbeddingService(real_db_session).embed_entities(
        project_id, "main", ["http://example.org/Contract"]
    )

    assert await _models(real_db_session, project_id) == ["new"]
