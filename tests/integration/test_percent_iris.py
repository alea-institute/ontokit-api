"""HTTP proofs, with real PostgreSQL and git, that IRIs holding escapes find their entity."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import quote
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.api.routes import analytics, quality, semantic_search
from ontokit.core.auth import CurrentUser, get_current_user, get_current_user_optional
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.change_event import EntityChangeEvent
from ontokit.models.embedding import EntityEmbedding
from ontokit.models.project import Project, ProjectMember
from ontokit.services.ontology import OntologyService

IRI = "http://example.test/caf%C3%A9"
CHILD = "http://example.test/child"
TURTLE = f"""@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<{IRI}> a owl:Class .
<{CHILD}> a owl:Class ; rdfs:subClassOf <{IRI}> .
"""


@pytest_asyncio.fixture
async def base(
    real_db_session: AsyncSession, tmp_path: Path
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    project_id = uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, TURTLE.encode(), "ontology.ttl")
    real_db_session.add(
        Project(
            id=project_id,
            name="Escapes",
            owner_id="owner",
            is_public=True,
            source_file_path=f"projects/{project_id}/ontology.ttl",
        )
    )
    await real_db_session.flush()
    real_db_session.add(
        EntityChangeEvent(
            project_id=project_id,
            branch="main",
            entity_iri=IRI,
            entity_type="class",
            event_type="create",
            user_id="owner",
            changed_fields=[],
        )
    )
    real_db_session.add(ProjectMember(project_id=project_id, user_id="owner", role="owner"))
    real_db_session.add_all(
        EntityEmbedding(
            project_id=project_id,
            branch="main",
            entity_iri=iri,
            entity_type="class",
            embedding_text=iri,
            embedding=[1.0, 0.0, 0.0],
            dimensions=3,
            provider="local",
            model_name="synthetic",
        )
        for iri in (IRI, CHILD)
    )
    await real_db_session.commit()
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    app = FastAPI()
    app.include_router(analytics.router, prefix="/projects")
    app.include_router(quality.router, prefix="/projects")
    app.include_router(semantic_search.router, prefix="/projects")
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_current_user_optional] = lambda: None
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(id="owner", name="Owner")
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    )
    with (
        patch("ontokit.git.bare_repository.get_bare_git_service", return_value=git),
        patch("ontokit.services.ontology.get_ontology_service", return_value=OntologyService()),
        patch("ontokit.services.storage.get_storage_service", return_value=MagicMock()),
    ):
        yield client, f"/projects/{project_id}"
    await client.aclose()
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == project_id))
    await real_db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("times", [1, 2], ids=["encoded-once", "encoded-twice"])
async def test_iri_with_an_escape_finds_its_history_and_references(
    base: tuple[httpx.AsyncClient, str], times: int
) -> None:
    client, project = base
    segment = IRI
    for _ in range(times):
        segment = quote(segment, safe="")

    history = await client.get(f"{project}/analytics/entity/{segment}/history")
    references = await client.get(f"{project}/entities/{segment}/references")

    assert history.json()["entity_iri"] == IRI
    assert history.json()["total"] == 1
    assert references.json()["target_iri"] == IRI
    assert [r["source_iri"] for g in references.json()["groups"] for r in g["references"]] == [
        CHILD
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("times", [1, 2], ids=["encoded-once", "encoded-twice"])
async def test_iri_with_an_escape_finds_similar_entities(
    base: tuple[httpx.AsyncClient, str], times: int
) -> None:
    client, project = base
    segment = IRI
    for _ in range(times):
        segment = quote(segment, safe="")

    similar = await client.get(f"{project}/entities/{segment}/similar", params={"branch": "main"})

    assert similar.status_code == 200, similar.text
    assert [entity["iri"] for entity in similar.json()] == [CHILD]
