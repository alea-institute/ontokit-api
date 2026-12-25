"""HTTP proofs, with real PostgreSQL and git, that connection changes keep the ontology readable."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.api.routes import projects, pull_requests
from ontokit.core.auth import (
    CurrentUser,
    get_current_user,
    get_current_user_optional,
    get_current_user_with_token,
)
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import GitHubIntegration
from ontokit.models.remote_sync import RemoteSyncConfig
from ontokit.services.project_service import ProjectService
from ontokit.services.pull_request_service import PullRequestService
from ontokit.services.suggestion_service import SuggestionService

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
ADDRESS = {"repo_owner": "example", "repo_name": "ontology"}
AddProject = Callable[..., Awaitable[UUID]]


@pytest_asyncio.fixture
async def add_project(
    real_db_session: AsyncSession, git: BareGitRepositoryService
) -> AsyncIterator[AddProject]:
    added: list[UUID] = []

    async def add(path: str, *, connected: bool) -> UUID:
        project_id = uuid4()
        added.append(project_id)
        git.initialize_repository(project_id, b"# edited\n", path)
        real_db_session.add(
            Project(
                id=project_id,
                name="Paths",
                owner_id="owner",
                is_public=True,
                source_file_path=f"bucket/projects/{project_id}/ontology.ttl",
            )
        )
        await real_db_session.flush()
        real_db_session.add(ProjectMember(project_id=project_id, user_id="owner", role="owner"))
        if connected:
            real_db_session.add(
                GitHubIntegration(
                    project_id=project_id,
                    ontology_file_path=path,
                    turtle_file_path=path,
                    connected_by_user_id="owner",
                    **ADDRESS,
                )
            )
        await real_db_session.commit()
        return project_id

    yield add
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id.in_(added)))
    await real_db_session.commit()


@pytest.fixture
def git(tmp_path: Path) -> BareGitRepositoryService:
    return BareGitRepositoryService(str(tmp_path))


@pytest_asyncio.fixture
async def client(
    real_db_session: AsyncSession, git: BareGitRepositoryService
) -> AsyncIterator[httpx.AsyncClient]:
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    def project_service(db: Annotated[AsyncSession, Depends(get_db)]) -> ProjectService:
        return ProjectService(db, git)

    def pull_request_service(db: Annotated[AsyncSession, Depends(get_db)]) -> PullRequestService:
        return PullRequestService(db, git)

    app = FastAPI()
    app.include_router(projects.router, prefix="/projects")
    app.include_router(pull_requests.router, prefix="/projects")
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[projects.get_git] = lambda: git
    app.dependency_overrides[projects.get_service] = project_service
    app.dependency_overrides[pull_requests.get_service] = pull_request_service
    app.dependency_overrides[get_current_user] = lambda: OWNER
    app.dependency_overrides[get_current_user_optional] = lambda: OWNER
    app.dependency_overrides[get_current_user_with_token] = lambda: (OWNER, "token")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as http:
        yield http


async def _read(client: httpx.AsyncClient, project_id: UUID) -> tuple[int, str | None]:
    project = (await client.get(f"/projects/{project_id}")).json()
    response = await client.get(
        f"/projects/{project_id}/revisions/file",
        params={"version": "main", "filename": project["git_ontology_path"]},
    )
    return response.status_code, response.json().get("content")


@pytest.mark.asyncio
async def test_disconnecting_keeps_the_ontology_readable(
    client: httpx.AsyncClient, add_project: AddProject
) -> None:
    project_id = await add_project("src/legal.ttl", connected=True)
    assert await _read(client, project_id) == (200, "# edited\n")

    removed = await client.delete(f"/projects/{project_id}/github-integration")

    assert removed.status_code == 204
    assert await _read(client, project_id) == (200, "# edited\n")
    # Connecting again without naming a path must not lose it either.
    again = await client.post(f"/projects/{project_id}/github-integration", json=ADDRESS)
    assert again.status_code == 201, again.text
    assert await _read(client, project_id) == (200, "# edited\n")


@pytest.mark.asyncio
async def test_disconnecting_forgets_a_path_that_never_worked(
    client: httpx.AsyncClient, add_project: AddProject, real_db_session: AsyncSession
) -> None:
    project_id = await add_project("ontology.ttl", connected=False)
    # Connections made before paths were checked can name a missing file.
    real_db_session.add(
        GitHubIntegration(project_id=project_id, turtle_file_path="src/absent.ttl", **ADDRESS)
    )
    await real_db_session.commit()

    await client.delete(f"/projects/{project_id}/github-integration")

    assert await _read(client, project_id) == (200, "# edited\n")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["src/other.ttl", "docs", "ontology.ttl/part.ttl"])
async def test_connecting_with_a_path_the_repository_lacks_is_refused(
    client: httpx.AsyncClient, add_project: AddProject, git: BareGitRepositoryService, path: str
) -> None:
    project_id = await add_project("ontology.ttl", connected=False)
    git.commit_changes(project_id, b"# notes\n", "docs/notes.md", "Notes", branch_name="main")

    refused = await client.post(
        f"/projects/{project_id}/github-integration", json={**ADDRESS, "turtle_file_path": path}
    )

    assert refused.status_code == 422, refused.text
    assert await _read(client, project_id) == (200, "# edited\n")


@pytest.mark.asyncio
async def test_changed_paths_are_saved_or_refused_never_ignored(
    client: httpx.AsyncClient, add_project: AddProject, git: BareGitRepositoryService
) -> None:
    project_id = await add_project("src/legal.ttl", connected=True)
    git.commit_changes(project_id, b"# moved\n", "src/moved.ttl", "Move", branch_name="main")
    url = f"/projects/{project_id}/github-integration"

    moved = await client.patch(url, json={"turtle_file_path": "src/moved.ttl"})
    assert moved.status_code == 200, moved.text
    assert moved.json()["turtle_file_path"] == "src/moved.ttl"
    assert await _read(client, project_id) == (200, "# moved\n")

    refused = await client.patch(url, json={"turtle_file_path": "src/absent.ttl"})
    assert refused.status_code == 422
    assert await _read(client, project_id) == (200, "# moved\n")


@pytest.mark.asyncio
async def test_transfer_that_disconnects_keeps_the_ontology_readable(
    client: httpx.AsyncClient, add_project: AddProject, real_db_session: AsyncSession
) -> None:
    project_id = await add_project("src/legal.ttl", connected=True)
    real_db_session.add(ProjectMember(project_id=project_id, user_id="successor", role="admin"))
    await real_db_session.commit()

    moved = await client.post(
        f"/projects/{project_id}/transfer-ownership?force=true", json={"new_owner_id": "successor"}
    )

    assert moved.status_code == 200, moved.text
    assert await _read(client, project_id) == (200, "# edited\n")


@pytest.mark.asyncio
async def test_suggestions_edit_the_same_file_after_disconnecting(
    client: httpx.AsyncClient,
    add_project: AddProject,
    real_db_session: AsyncSession,
    git: BareGitRepositoryService,
) -> None:
    project_id = await add_project("src/legal.ttl", connected=True)
    await client.delete(f"/projects/{project_id}/github-integration")
    real_db_session.expire_all()

    suggestions = SuggestionService(real_db_session, git)
    project = await suggestions._get_project(project_id)

    assert suggestions._get_git_ontology_path(project) == "src/legal.ttl"


@pytest.mark.asyncio
async def test_webhook_watches_a_changed_path(
    client: httpx.AsyncClient,
    add_project: AddProject,
    real_db_session: AsyncSession,
    git: BareGitRepositoryService,
) -> None:
    project_id = await add_project("src/legal.ttl", connected=True)
    git.commit_changes(project_id, b"# moved\n", "src/moved.ttl", "Move", branch_name="main")
    url = f"/projects/{project_id}/github-integration"
    await client.patch(url, json={"webhooks_enabled": True})

    moved = await client.patch(
        url, json={"ontology_file_path": "src/moved.ttl", "turtle_file_path": "src/moved.ttl"}
    )

    assert moved.status_code == 200, moved.text
    watched = select(RemoteSyncConfig.file_path).where(RemoteSyncConfig.project_id == project_id)
    assert await real_db_session.scalar(watched) == "src/moved.ttl"
