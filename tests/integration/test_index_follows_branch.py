"""HTTP proofs, with real PostgreSQL and git, that indexed reads follow the branch head."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from rdflib import Graph
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.api.routes import projects
from ontokit.core.auth import CurrentUser, get_current_user, get_current_user_optional
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.services.ontology import OntologyService
from ontokit.services.ontology_index import OntologyIndexService

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
NS = "http://example.test/o#"
BEFORE = f"""@prefix : <{NS}> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
:Root a owl:Class ; rdfs:label "Root" .
"""
AFTER = BEFORE + ':Child a owl:Class ; rdfs:label "Child" ; rdfs:subClassOf :Root .\n'


class Api:
    def __init__(
        self,
        client: httpx.AsyncClient,
        git: BareGitRepositoryService,
        db: AsyncSession,
        project_id: UUID,
        pool: AsyncMock,
    ) -> None:
        self.client, self.git, self.db = client, git, db
        self.project_id, self.pool = project_id, pool

    def head(self) -> str:
        return self.git.get_repository(self.project_id).get_branch_commit_hash("main")

    def commit(self, content: str) -> None:
        """Move the branch the way a remote sync or a settings change does."""
        self.git.commit_changes(
            self.project_id, content.encode(), "ontology.ttl", "Change", branch_name="main"
        )

    async def index(self, content: str) -> None:
        """Index ``content`` as the worker does for the current head."""
        graph = Graph().parse(data=content, format="turtle")
        await OntologyIndexService(self.db).full_reindex(
            self.project_id, "main", graph, self.head()
        )
        await self.db.commit()

    async def get(self, path: str, **params: str) -> dict[str, object]:
        response = await self.client.get(
            f"/projects/{self.project_id}/ontology/{path}", params={"branch": "main", **params}
        )
        assert response.status_code == 200, response.text
        return response.json()

    def rebuilds(self) -> list[tuple[object, ...]]:
        return [call.args for call in self.pool.enqueue_job.await_args_list]


@pytest_asyncio.fixture
async def api(real_db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[Api]:
    db, project_id = real_db_session, uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, BEFORE.encode(), "ontology.ttl")
    project = Project(
        id=project_id,
        name="Index",
        owner_id=OWNER.id,
        source_file_path=f"projects/{project_id}/ontology.ttl",
    )
    project.members.append(ProjectMember(user_id=OWNER.id, role="owner"))
    db.add(project)
    await db.commit()
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session

    ontology, pool = OntologyService(), AsyncMock()
    app = FastAPI()
    app.include_router(projects.router, prefix="/projects")
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[projects.get_git] = lambda: git
    app.dependency_overrides[projects.get_storage] = lambda: MagicMock()
    app.dependency_overrides[get_current_user] = lambda: OWNER
    app.dependency_overrides[get_current_user_optional] = lambda: OWNER
    with (
        patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=pool)),
        patch.object(projects, "get_ontology_service", return_value=ontology),
        patch.object(projects, "get_storage_service", return_value=MagicMock()),
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield Api(client, git, db, project_id, pool)
    await db.rollback()
    await OntologyIndexService(db).delete_project_index(project_id)
    await db.execute(delete(Project).where(Project.id == project_id))
    await db.commit()


@pytest.mark.asyncio
async def test_reads_show_a_commit_that_nobody_indexed(api: Api) -> None:
    await api.index(BEFORE)
    api.commit(AFTER)

    tree = await api.get("tree")
    found = await api.get("search", q="Child")

    assert [node["child_count"] for node in tree["nodes"]] == [1]  # type: ignore[attr-defined]
    assert found["total"] == 1
    # The next reads can use the index again.
    assert api.rebuilds()
    assert {job[:4] for job in api.rebuilds()} == {
        ("run_ontology_index_task", str(api.project_id), "main", api.head())
    }


@pytest.mark.asyncio
async def test_current_index_still_answers(api: Api) -> None:
    # Content that differs from git shows which source answered.
    await api.index(AFTER)

    tree = await api.get("tree")

    assert [node["child_count"] for node in tree["nodes"]] == [1]  # type: ignore[attr-defined]
    assert api.rebuilds() == []


@pytest.mark.asyncio
async def test_lost_queue_does_not_hide_the_commit(api: Api) -> None:
    await api.index(BEFORE)
    api.commit(AFTER)
    api.pool.enqueue_job.side_effect = ConnectionError("queue is down")

    tree = await api.get("tree")

    assert [node["child_count"] for node in tree["nodes"]] == [1]  # type: ignore[attr-defined]
