"""HTTP proof, with real PostgreSQL and git, that a save parses the parent only when needed.

Each parse of a large ontology takes seconds and sets off garbage collections that stop
every thread. The parent's graph is normally in memory since the last save.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from rdflib import Graph
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.api.routes import projects
from ontokit.core.auth import CurrentUser, get_current_user
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.change_event import EntityChangeEvent
from ontokit.models.project import Project, ProjectMember
from ontokit.services.ontology import OntologyService

pytestmark = pytest.mark.integration

NS = "http://example.test/o#"


def turtle(*names: str) -> str:
    return "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n" + "".join(
        f"<{NS}{name}> a owl:Class .\n" for name in names
    )


class Editor:
    def __init__(self, client: httpx.AsyncClient, git: BareGitRepositoryService, pid: UUID) -> None:
        self.client, self.git, self.project_id = client, git, pid

    def head(self) -> str:
        return self.git.get_repository(self.project_id).get_branch_commit_hash("main")

    async def save(self, *names: str) -> str:
        response = await self.client.put(
            f"/projects/{self.project_id}/source",
            json={
                "content": turtle(*names),
                "commit_message": "Edit",
                "base_revision": self.head(),
            },
        )
        assert response.status_code == 200, response.text
        return str(response.json()["commit_hash"])


@pytest_asyncio.fixture
async def editor(real_db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[Editor]:
    db, project_id = real_db_session, uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, turtle("A").encode(), "ontology.ttl")
    project = Project(
        id=project_id,
        name="Reuse",
        owner_id="owner",
        source_file_path=f"projects/{project_id}/ontology.ttl",
    )
    project.members.append(ProjectMember(user_id="owner", role="owner"))
    db.add(project)
    await db.commit()
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)
    ontology = OntologyService()

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session

    app = FastAPI()
    app.include_router(projects.router, prefix="/projects")
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[projects.get_git] = lambda: git
    app.dependency_overrides[projects.get_storage] = lambda: AsyncMock()
    app.dependency_overrides[projects.get_ontology] = lambda: ontology
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(id="owner", name="Owner")
    with patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield Editor(client, git, project_id)
    await db.rollback()
    await db.execute(delete(Project).where(Project.id == project_id))
    await db.commit()


@pytest.fixture
def parses(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    counted: list[int] = []
    original = Graph.parse

    def counting(self: Graph, *args: Any, **kwargs: Any) -> Any:
        counted.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Graph, "parse", counting)
    return counted


async def events(db: AsyncSession, commit: str) -> set[tuple[str, str]]:
    rows = await db.execute(
        select(EntityChangeEvent.entity_iri, EntityChangeEvent.event_type).where(
            EntityChangeEvent.commit_hash == commit
        )
    )
    return {(iri.removeprefix(NS), kind) for iri, kind in rows}


@pytest.mark.asyncio
async def test_second_save_parses_only_the_posted_text(
    editor: Editor, parses: list[int], real_db_session: AsyncSession
) -> None:
    await editor.save("A", "B")
    parses.clear()

    commit = await editor.save("A", "C")

    assert len(parses) == 1
    assert await events(real_db_session, commit) == {("B", "delete"), ("C", "create")}


@pytest.mark.asyncio
async def test_commit_from_another_process_is_not_credited_to_the_next_save(
    editor: Editor, parses: list[int], real_db_session: AsyncSession
) -> None:
    await editor.save("A", "B")
    editor.git.commit_changes(
        editor.project_id,
        turtle("A", "B", "Elsewhere").encode(),
        "ontology.ttl",
        "From the worker",
        branch_name="main",
    )
    parses.clear()

    commit = await editor.save("A", "B", "Elsewhere", "Mine")

    assert len(parses) == 2
    assert await events(real_db_session, commit) == {("Mine", "create")}
