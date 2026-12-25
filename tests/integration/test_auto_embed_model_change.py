"""A model change during a single-entity refresh wins: real PostgreSQL, real Git."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.config import settings
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.embedding import EntityEmbedding, ProjectEmbeddingConfig
from ontokit.models.project import Project
from ontokit.schemas.embeddings import EmbeddingConfigUpdate
from ontokit.services import embedding_service, ontology
from ontokit.services.embedding_service import EmbeddingService

SOURCE = b"""@prefix : <http://example.org/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
:Contract a owl:Class . :Lease a owl:Class .
"""
IRIS = ["http://example.org/Contract", "http://example.org/Lease"]


class FakeProvider:
    """A provider that lets the owner switch the model while the first call runs."""

    provider_name = "local"
    dimensions = 3
    bind: object = None
    calls: list[str] = []

    def __init__(self, _provider: str, model: str, _key: str | None = None) -> None:
        self.model_id = model

    async def embed_text(self, _text: str) -> list[float]:
        FakeProvider.calls.append(self.model_id)
        if len(FakeProvider.calls) == 1:
            async with AsyncSession(FakeProvider.bind, expire_on_commit=False) as other:  # type: ignore[arg-type]
                project = await other.scalar(
                    select(ProjectEmbeddingConfig.project_id).where(
                        ProjectEmbeddingConfig.model_name == "old"
                    )
                )
                assert project is not None
                await EmbeddingService(other).update_config(
                    project, EmbeddingConfigUpdate(model_name="new")
                )
        return [1.0, 0.0, 0.0]


@pytest_asyncio.fixture
async def project_id(
    real_db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[UUID, None]:
    monkeypatch.setattr(settings, "git_repos_base_path", str(tmp_path))
    monkeypatch.setattr(embedding_service, "get_embedding_provider", FakeProvider)
    monkeypatch.setattr(FakeProvider, "bind", real_db_session.bind)
    monkeypatch.setattr(FakeProvider, "calls", [])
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


async def test_refresh_stores_vectors_of_the_new_model_only(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    await EmbeddingService(real_db_session).embed_entities(project_id, "main", IRIS)

    rows = await real_db_session.execute(
        select(EntityEmbedding.entity_iri, EntityEmbedding.model_name).where(
            EntityEmbedding.project_id == project_id
        )
    )
    assert {row.entity_iri: row.model_name for row in rows} == dict.fromkeys(IRIS, "new")
    # Only the entity caught by the change is embedded twice.
    assert FakeProvider.calls == ["old", "new", "new"]
