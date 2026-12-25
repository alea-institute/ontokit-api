"""HTTP proofs, with real PostgreSQL and git, that revision history is complete, paged, and fast."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import httpx
import pygit2
import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.api.routes import projects
from ontokit.core.auth import get_current_user_optional
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project
from ontokit.services.project_service import ProjectService

START = 1_700_000_000


class Api:
    def __init__(
        self, client: httpx.AsyncClient, git: BareGitRepositoryService, project_id: UUID
    ) -> None:
        self.client = client
        self.git = git
        self.project_id = project_id
        self.repo = git.get_repository(project_id).repo

    def commit(self, branch: str, count: int, start: int = START, step: int = 60) -> list[str]:
        """Add empty commits quickly, without going through the service."""
        ref = self.repo.references[f"refs/heads/{branch}"]
        head = ref.peel(pygit2.Commit)
        parent, tree, added = head.id, head.tree_id, []
        for index in range(count):
            author = pygit2.Signature("Editor", "editor@example.test", start + index * step, 0)
            parent = self.repo.create_commit(None, author, author, f"c{index}", tree, [parent])
            added.append(str(parent))
        ref.set_target(parent)
        return added

    async def page(self, **params: int) -> dict[str, object]:
        response = await self.client.get(f"/projects/{self.project_id}/revisions", params=params)
        assert response.status_code == 200, response.text
        body: dict[str, object] = response.json()
        return body


def _hashes(page: dict[str, object]) -> list[str]:
    commits = page["commits"]
    assert isinstance(commits, list)
    return [commit["hash"] for commit in commits]


@pytest_asyncio.fixture
async def api(real_db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[Api]:
    project_id = uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, b"# start\n", "ontology.ttl")
    real_db_session.add(Project(id=project_id, name="History", owner_id="owner", is_public=True))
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
    app.dependency_overrides[get_current_user_optional] = lambda: None
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    )
    yield Api(client, git, project_id)
    await client.aclose()
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == project_id))
    await real_db_session.commit()


@pytest.mark.asyncio
async def test_pages_cover_every_commit_once(api: Api) -> None:
    api.commit("main", 7)
    api.git.create_branch(api.project_id, "topic", "main")
    api.commit("topic", 3, start=START + 1000)
    # Commits made within one second must still page in one order.
    api.commit("main", 4, start=START + 2000, step=0)

    pages = [await api.page(skip=skip, limit=5) for skip in (0, 5, 10, 15)]
    seen = [commit for page in pages for commit in _hashes(page)]

    assert [page["total"] for page in pages] == [15] * 4
    assert len(seen) == len(set(seen)) == 15


@pytest.mark.asyncio
async def test_parent_never_precedes_its_child(api: Api) -> None:
    """A computer with a slow clock can date a commit before its parent."""
    parent = api.commit("main", 1, start=START + 5000)[0]
    child = api.commit("main", 1, start=START)[0]

    order = _hashes(await api.page())

    assert order.index(child) < order.index(parent)


@pytest.mark.asyncio
async def test_one_broken_branch_does_not_hide_the_history(api: Api) -> None:
    api.commit("main", 2)
    # A branch whose commit is missing, as an interrupted copy leaves it.
    heads = Path(api.repo.path) / "refs" / "heads"
    (heads / "a-broken").write_text("1" * 40 + "\n")

    assert (await api.page())["total"] == 3


@pytest.mark.asyncio
async def test_many_branches_share_one_walk(api: Api) -> None:
    api.commit("main", 2000)
    for index in range(100):
        api.git.create_branch(api.project_id, f"topic-{index}", "main")

    started = time.perf_counter()
    page = await api.page()

    # One walk for each branch took over two seconds here; one shared walk takes milliseconds.
    assert time.perf_counter() - started < 1.0
    assert page["total"] == 2001


@pytest.mark.asyncio
async def test_oversized_skip_is_an_empty_page_or_the_callers_error(api: Api) -> None:
    url = f"/projects/{api.project_id}/revisions"

    largest = await api.client.get(url, params={"skip": 2**63 - 1})
    beyond = await api.client.get(url, params={"skip": 2**63})

    assert (largest.status_code, largest.json()["commits"]) == (200, [])
    assert beyond.status_code == 422
