"""HTTP proofs, with real PostgreSQL and git, that ontology reads follow the branch head."""

from __future__ import annotations

import asyncio
import threading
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

from ontokit.api.dependencies import _graph_load_locks
from ontokit.api.routes import projects, quality
from ontokit.core.auth import CurrentUser, get_current_user, get_current_user_optional
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import GitHubIntegration
from ontokit.services.indexed_ontology import IndexedOntologyService
from ontokit.services.ontology import OntologyService

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
NS = "http://example.test/o#"
HEADER = f"""@prefix : <{NS}> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<http://example.test/o> a owl:Ontology .
:Root a owl:Class ; rdfs:label "Root" .
"""
CHILD = ':Child a owl:Class ; rdfs:label "Child" ; rdfs:subClassOf :Root .\n'


class Api:
    def __init__(self, client: httpx.AsyncClient, git: BareGitRepositoryService, pid: UUID) -> None:
        self.client = client
        self.git = git
        self.project_id = pid

    def commit(self, body: str, branch: str = "main") -> None:
        """Move the branch the way a merge, suggestion, or worker does: git only."""
        self.git.commit_changes(
            project_id=self.project_id,
            ontology_content=(HEADER + body).encode(),
            filename="ontology.ttl",
            message="Change",
            author_name="Editor",
            author_email="editor@example.test",
            branch_name=branch,
        )

    async def root_children(self, branch: str = "main") -> int:
        response = await self.client.get(
            f"/projects/{self.project_id}/ontology/tree", params={"branch": branch}
        )
        assert response.status_code == 200, response.text
        return next(n["child_count"] for n in response.json()["nodes"] if n["iri"] == NS + "Root")

    async def references(self, branch: str | None = None) -> list[str]:
        response = await self.client.get(
            f"/projects/{self.project_id}/entities/{NS.replace('#', '%23')}Root/references",
            params={"branch": branch} if branch else {},
        )
        assert response.status_code == 200, response.text
        return [r["source_iri"] for g in response.json()["groups"] for r in g["references"]]


@pytest_asyncio.fixture
async def api(real_db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[Api]:
    project_id = uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, HEADER.encode(), "ontology.ttl")
    project = Project(
        id=project_id,
        name="Graph cache",
        owner_id=OWNER.id,
        is_public=True,
        source_file_path=f"projects/{project_id}/ontology.ttl",
    )
    project.members.append(ProjectMember(user_id=OWNER.id, role="owner"))
    real_db_session.add(project)
    await real_db_session.commit()
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    ontology = OntologyService()
    app = FastAPI()
    app.include_router(projects.router, prefix="/projects")
    app.include_router(quality.router, prefix="/projects")
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[projects.get_git] = lambda: git
    app.dependency_overrides[projects.get_storage] = lambda: AsyncMock()
    app.dependency_overrides[get_current_user] = lambda: OWNER
    app.dependency_overrides[get_current_user_optional] = lambda: OWNER
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    )
    with (
        patch("ontokit.git.bare_repository.get_bare_git_service", return_value=git),
        patch("ontokit.services.ontology.get_ontology_service", return_value=ontology),
        patch.object(projects, "get_ontology_service", return_value=ontology),
        # The shared job pool would outlive this test's event loop.
        patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)),
        patch("ontokit.services.storage.get_storage_service", return_value=MagicMock()),
    ):
        yield Api(client, git, project_id)
    await client.aclose()
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == project_id))
    await real_db_session.commit()


@pytest.mark.asyncio
async def test_tree_shows_a_commit_made_outside_the_source_editor(api: Api) -> None:
    assert await api.root_children() == 0
    api.commit(CHILD)
    assert await api.root_children() == 1


@pytest.mark.asyncio
async def test_cross_references_show_a_commit_made_outside_the_source_editor(api: Api) -> None:
    assert await api.references() == []
    api.commit(CHILD)
    assert await api.references() == [NS + "Child"]


@pytest.mark.asyncio
async def test_reused_branch_name_does_not_show_the_deleted_branch(api: Api) -> None:
    api.git.create_branch(api.project_id, "topic", "main")
    api.commit(CHILD, "topic")
    assert await api.root_children("topic") == 1

    api.git.delete_branch(api.project_id, "topic", force=True)
    gone = await api.client.get(
        f"/projects/{api.project_id}/ontology/tree", params={"branch": "topic"}
    )
    assert gone.status_code == 422
    assert not _graph_load_locks

    api.git.create_branch(api.project_id, "topic", "main")
    assert await api.root_children("topic") == 0


@pytest.mark.asyncio
async def test_unchanged_branch_is_parsed_once_for_simultaneous_readers(api: Api) -> None:
    parse = OntologyService.load_from_git
    loads = 0

    async def counted(self: OntologyService, *args: object) -> object:
        nonlocal loads
        loads += 1
        return await parse(self, *args)  # type: ignore[arg-type]

    with patch.object(OntologyService, "load_from_git", counted):
        await asyncio.gather(api.root_children(), api.root_children(), api.references())
        await api.root_children()
    assert loads == 1


@pytest.mark.asyncio
async def test_a_save_never_takes_the_graph_from_a_reader(api: Api) -> None:
    """A save works in threads after its commit, so readers under way still need a graph."""
    reader_checked, committing = asyncio.Event(), asyncio.Event()
    reader_done = threading.Event()
    committed = False
    use_index = IndexedOntologyService._should_use_index
    commit_changes, parse = api.git.commit_changes, Graph.parse

    async def pause_after_the_freshness_check(
        self: IndexedOntologyService, project_id: UUID, branch: str
    ) -> bool:
        reader_checked.set()
        await asyncio.wait_for(committing.wait(), timeout=10)
        return await use_index(self, project_id, branch)

    def commit(*args: object, **kwargs: object) -> object:
        nonlocal committed
        result = commit_changes(*args, **kwargs)  # type: ignore[arg-type]
        committed = True
        # The save may not parse again, so the reader resumes at its next pause.
        committing.set()
        return result

    def hold_the_reparse(self: Graph, *args: object, **kwargs: object) -> Graph:
        nonlocal committed
        if committed:
            committed = False  # hold only the first parse after the commit
            reader_done.wait(timeout=2)
        return parse(self, *args, **kwargs)  # type: ignore[arg-type]

    with (
        patch.object(IndexedOntologyService, "_should_use_index", pause_after_the_freshness_check),
        patch.object(api.git, "commit_changes", commit),
        patch.object(Graph, "parse", hold_the_reparse),
    ):
        reading = asyncio.create_task(api.root_children())
        await asyncio.wait_for(reader_checked.wait(), timeout=10)
        saving = asyncio.create_task(
            api.client.put(
                f"/projects/{api.project_id}/source",
                json={
                    "content": HEADER + CHILD,
                    "commit_message": "Add a class",
                    "base_revision": api.git.get_repository(api.project_id).get_branch_commit_hash(
                        "main"
                    ),
                },
            )
        )
        try:
            assert await reading in (0, 1)
        finally:
            reader_done.set()
            saved = await saving

    assert saved.status_code == 200, saved.text
    assert await api.root_children() == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("branch", [None, "main"])
async def test_cross_references_read_the_file_a_github_project_edits(
    api: Api, real_db_session: AsyncSession, branch: str | None
) -> None:
    """A GitHub project's file keeps its repository path, not the import's file name."""
    path = "src/onto/animals.ttl"
    api.git.commit_changes(
        project_id=api.project_id,
        ontology_content=(HEADER + CHILD).encode(),
        filename=path,
        message="Import",
        author_name="Editor",
        author_email="editor@example.test",
        branch_name="main",
    )
    real_db_session.add(
        GitHubIntegration(
            project_id=api.project_id,
            repo_owner="example",
            repo_name="onto",
            ontology_file_path=path,
        )
    )
    await real_db_session.commit()

    assert await api.references(branch) == [NS + "Child"]
