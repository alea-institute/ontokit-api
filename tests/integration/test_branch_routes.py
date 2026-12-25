"""HTTP proofs, with real PostgreSQL and git, that branch routes keep both stores in step."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Annotated
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.api.routes import projects
from ontokit.core.auth import CurrentUser, get_current_user
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.branch_metadata import BranchMetadata
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import PullRequest
from ontokit.services.branch_lock import branch_write_lock
from ontokit.services.project_service import ProjectService

EDITOR = CurrentUser(id="editor", name="Editor", email="editor@example.test")
OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
OPERATOR = CurrentUser(id="operator", name="Operator", email="operator@example.test")


class Api:
    def __init__(
        self, db: AsyncSession, git: BareGitRepositoryService, project_id: UUID, app: FastAPI
    ) -> None:
        self.db = db
        self.git = git
        self.project_id = project_id
        self.sessions = async_sessionmaker(db.bind, expire_on_commit=False)
        self._app = app
        self._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        )

    def act_as(self, user: CurrentUser) -> None:
        self._app.dependency_overrides[get_current_user] = lambda: user

    async def create(self, name: str) -> httpx.Response:
        return await self._client.post(f"/projects/{self.project_id}/branches", json={"name": name})

    async def remove(self, name: str) -> httpx.Response:
        return await self._client.delete(f"/projects/{self.project_id}/branches/{name}?force=true")

    async def checkout(self, name: str) -> httpx.Response:
        return await self._client.post(f"/projects/{self.project_id}/branches/{name}/checkout")

    def branches(self) -> set[str]:
        return {branch.name for branch in self.git.list_branches(self.project_id)}

    async def creator(self, name: str) -> str | None:
        await self.db.rollback()
        return await self.db.scalar(
            select(BranchMetadata.created_by_id).where(
                BranchMetadata.project_id == self.project_id, BranchMetadata.branch_name == name
            )
        )

    async def close(self) -> None:
        await self._client.aclose()


@pytest_asyncio.fixture
async def api(real_db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[Api]:
    project_id = uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, b"# start\n", "ontology.ttl")
    project = Project(id=project_id, name="Branches", owner_id=OWNER.id, is_public=True)
    project.members.extend(
        [
            ProjectMember(user_id=OWNER.id, role="owner"),
            ProjectMember(user_id=EDITOR.id, role="editor"),
        ]
    )
    real_db_session.add(project)
    await real_db_session.commit()
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    def service(db: Annotated[AsyncSession, Depends(get_db)]) -> ProjectService:
        return ProjectService(db, git)

    app = FastAPI()
    app.include_router(projects.router, prefix="/projects")
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[projects.get_git] = lambda: git
    app.dependency_overrides[projects.get_service] = service
    result = Api(real_db_session, git, project_id, app)
    result.act_as(EDITOR)
    try:
        yield result
    finally:
        await result.close()
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == project_id))
        await real_db_session.commit()


def _fail_commit(times: int = 1) -> Callable[[AsyncSession], object]:
    commit = AsyncSession.commit
    failures = iter(range(times))

    async def fail(self: AsyncSession) -> None:
        if next(failures, None) is not None:
            raise ConnectionError("lost")
        await commit(self)

    return fail


@pytest.mark.asyncio
async def test_name_can_be_reused_after_its_branch_vanished(api: Api) -> None:
    """A git push can delete a branch without touching its creator record."""
    api.act_as(OWNER)
    assert (await api.create("topic")).status_code == 201
    api.git.delete_branch(api.project_id, "topic", force=True)

    api.act_as(EDITOR)
    response = await api.create("topic")

    assert response.status_code == 201
    assert await api.creator("topic") == EDITOR.id
    assert (await api.remove("topic")).status_code == 204


@pytest.mark.asyncio
async def test_failed_create_leaves_no_branch(api: Api) -> None:
    with patch.object(AsyncSession, "commit", _fail_commit()):
        assert (await api.create("topic")).status_code == 500

    assert "topic" not in api.branches()
    assert (await api.create("topic")).status_code == 201


@pytest.mark.asyncio
async def test_failed_delete_keeps_the_branch(api: Api) -> None:
    assert (await api.create("topic")).status_code == 201
    with patch.object(AsyncSession, "commit", _fail_commit()):
        assert (await api.remove("topic")).status_code == 500

    assert "topic" in api.branches()
    assert await api.creator("topic") == EDITOR.id
    assert (await api.remove("topic")).status_code == 204


@pytest.mark.asyncio
async def test_missing_branch_is_not_found(api: Api) -> None:
    api.act_as(OWNER)
    assert (await api.remove("ghost")).status_code == 404
    assert (await api.checkout("ghost")).status_code == 404
    # Refusing to delete the default branch is still a bad request.
    assert (await api.remove("main")).status_code == 400


@pytest.mark.asyncio
async def test_delete_waits_for_a_pull_request_being_opened(api: Api) -> None:
    assert (await api.create("topic")).status_code == 201
    async with api.sessions() as holder:
        async with branch_write_lock(holder, api.project_id, "topic"):
            removal = asyncio.create_task(api.remove("topic"))
            await asyncio.sleep(0.3)
            holder.add(
                PullRequest(
                    project_id=api.project_id,
                    pr_number=1,
                    title="Topic",
                    source_branch="topic",
                    target_branch="main",
                    author_id=EDITOR.id,
                )
            )
            await holder.commit()
        response = await asyncio.wait_for(removal, timeout=5)

    assert response.status_code == 409
    assert "topic" in api.branches()


@pytest.mark.asyncio
async def test_superadmin_can_delete_the_branch_it_is_offered(api: Api) -> None:
    assert (await api.create("topic")).status_code == 201
    with patch.object(CurrentUser, "is_superadmin", True):
        api.act_as(OPERATOR)
        response = await api.remove("topic")

    assert response.status_code == 204
    assert "topic" not in api.branches()
