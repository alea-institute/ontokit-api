"""Embeddings refreshed after a save match the branch: real PostgreSQL, real Git, fake provider."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from rdflib import Graph
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.config import settings
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.embedding import EntityEmbedding, ProjectEmbeddingConfig
from ontokit.models.project import Project
from ontokit.services import ontology as ontology_module
from ontokit.services.embedding_service import EmbeddingService
from ontokit.services.ontology import OntologyService
from ontokit.worker import run_batch_entity_embed_task

pytestmark = pytest.mark.usefixtures("ontology", "provider")

PREFIX = """@prefix : <http://example.org/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
"""
CONTRACT = ':Contract a owl:Class ; rdfs:label "Contract" .\n'
LEASE = ':Lease a owl:Class ; rdfs:label "{}" .\n'
CONTRACT_IRI, LEASE_IRI = "http://example.org/Contract", "http://example.org/Lease"


class FakeProvider:
    provider_name = "local"
    model_id = "fake"
    dimensions = 3

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.before_reply: Callable[[], Awaitable[None]] | None = None

    async def embed_text(self, text: str) -> list[float]:
        self.texts.append(text)
        if self.before_reply is not None:
            hook, self.before_reply = self.before_reply, None
            await hook()
        return [1.0, 0.0, 0.0]


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    fake = FakeProvider()
    monkeypatch.setattr(EmbeddingService, "_get_provider", AsyncMock(return_value=fake))
    return fake


@pytest.fixture
def ontology(monkeypatch: pytest.MonkeyPatch) -> OntologyService:
    """The worker's process-wide ontology service, with an empty graph cache."""
    service = OntologyService()
    monkeypatch.setattr(ontology_module, "get_ontology_service", lambda *_args: service)
    monkeypatch.setattr("ontokit.services.storage.get_storage_service", MagicMock())
    return service


@pytest_asyncio.fixture
async def project_id(
    real_db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[UUID, None]:
    monkeypatch.setattr(settings, "git_repos_base_path", str(tmp_path))
    pid = uuid4()
    real_db_session.add(Project(id=pid, name="Embed", owner_id="owner", source_file_path="o.ttl"))
    await real_db_session.flush()
    real_db_session.add(
        ProjectEmbeddingConfig(project_id=pid, provider="local", model_name="fake", dimensions=3)
    )
    await real_db_session.commit()
    BareGitRepositoryService().initialize_repository(
        pid, (PREFIX + CONTRACT + LEASE.format("Lease")).encode(), "o.ttl"
    )
    yield pid
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == pid))
    await real_db_session.commit()


def _commit(project_id: UUID, body: str) -> None:
    BareGitRepositoryService().commit_changes(
        project_id,
        (PREFIX + body).encode(),
        "o.ttl",
        "Edit",
        "Owner",
        "owner@example.test",
        "main",
    )


async def _refresh(db: AsyncSession, project_id: UUID, *iris: str) -> dict[str, str | None]:
    await run_batch_entity_embed_task({"db": db}, str(project_id), "main", list(iris))
    rows = await db.execute(
        select(EntityEmbedding.entity_iri, EntityEmbedding.label).where(
            EntityEmbedding.project_id == project_id
        )
    )
    return {row.entity_iri: row.label for row in rows}


@pytest.mark.asyncio
async def test_worker_that_never_loaded_the_branch_still_embeds(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    assert await _refresh(real_db_session, project_id, LEASE_IRI) == {LEASE_IRI: "Lease"}


@pytest.mark.asyncio
async def test_embeds_the_saved_text_not_the_graph_cached_before_the_save(
    real_db_session: AsyncSession,
    project_id: UUID,
    ontology: OntologyService,
) -> None:
    before = Graph().parse(data=PREFIX + LEASE.format("Lease"), format="turtle")
    ontology.set_graph(project_id, "main", before)
    _commit(project_id, CONTRACT + LEASE.format("Tenancy"))

    assert await _refresh(real_db_session, project_id, LEASE_IRI) == {LEASE_IRI: "Tenancy"}


@pytest.mark.asyncio
async def test_deleted_entity_loses_its_embedding_even_when_embedding_fails(
    real_db_session: AsyncSession, project_id: UUID, provider: FakeProvider
) -> None:
    await _refresh(real_db_session, project_id, CONTRACT_IRI, LEASE_IRI)
    _commit(project_id, CONTRACT)
    provider.before_reply = AsyncMock(side_effect=RuntimeError("provider down"))

    with pytest.raises(RuntimeError, match="provider down"):
        await _refresh(real_db_session, project_id, CONTRACT_IRI, LEASE_IRI)

    assert await _refresh(real_db_session, project_id) == {CONTRACT_IRI: "Contract"}


@pytest.mark.asyncio
async def test_save_during_embedding_wins(
    real_db_session: AsyncSession, project_id: UUID, provider: FakeProvider
) -> None:
    async def save_again() -> None:
        _commit(project_id, CONTRACT + LEASE.format("Tenancy"))

    provider.before_reply = save_again
    embedded = await _refresh(real_db_session, project_id, LEASE_IRI, CONTRACT_IRI)

    assert embedded == {LEASE_IRI: "Tenancy", CONTRACT_IRI: "Contract"}
    # Only the entity whose text changed is sent again.
    assert provider.texts == ["class: Lease", "class: Tenancy", "class: Contract"]
