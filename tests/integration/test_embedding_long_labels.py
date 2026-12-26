"""A label longer than its column does not fail an embedding job."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.config import settings
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.embedding import EntityEmbedding
from ontokit.models.project import Project
from ontokit.services import ontology
from ontokit.services.embedding_service import EmbeddingService

LONG_LABEL = "Clause " * 100
SOURCE = f"""@prefix : <http://example.org/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
:Clause a owl:Class ; rdfs:label "{LONG_LABEL}" .
""".encode()


class FakeProvider:
    provider_name = "local"
    model_id = "all-MiniLM-L6-v2"
    dimensions = 3

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def embed_text(self, text: str) -> list[float]:
        return (await self.embed_batch([text]))[0]

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        self.texts += texts
        return [[1.0, 0.0, 0.0] for _ in texts]


@pytest_asyncio.fixture
async def project_id(
    real_db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[UUID, None]:
    monkeypatch.setattr(settings, "git_repos_base_path", str(tmp_path))
    monkeypatch.setattr(ontology, "get_ontology_service", lambda *_: ontology.OntologyService())
    monkeypatch.setattr("ontokit.services.storage.get_storage_service", MagicMock())
    pid = uuid4()
    real_db_session.add(Project(id=pid, name="Labels", owner_id="owner", source_file_path="o.ttl"))
    await real_db_session.commit()
    BareGitRepositoryService().initialize_repository(pid, SOURCE, "o.ttl")
    yield pid
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == pid))
    await real_db_session.commit()


@pytest.mark.parametrize("whole_project", [True, False])
async def test_long_label_is_embedded_in_full_and_stored_cut(
    real_db_session: AsyncSession,
    project_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
    whole_project: bool,
) -> None:
    provider = FakeProvider()
    monkeypatch.setattr(EmbeddingService, "_get_provider", AsyncMock(return_value=provider))
    service = EmbeddingService(real_db_session)

    if whole_project:
        await service.embed_project(project_id, "main", uuid4())
    else:
        await service.embed_entities(project_id, "main", ["http://example.org/Clause"])

    label = await real_db_session.scalar(
        select(EntityEmbedding.label).where(EntityEmbedding.project_id == project_id)
    )
    assert label == LONG_LABEL[:500]
    assert LONG_LABEL.strip() in provider.texts[0]
