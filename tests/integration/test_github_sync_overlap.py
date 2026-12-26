"""Two syncs of one project take turns, so a healthy mirror never reports a fault."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pygit2
import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.git.bare_repository import BareGitRepositoryService, BareOntologyRepository
from ontokit.models.project import Project
from ontokit.models.pull_request import GitHubIntegration
from ontokit.services.github_sync import sync_github_project


@pytest.fixture(autouse=True)
def authorized(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "ontokit.services.github_sync.authorize_integration_target",
        AsyncMock(return_value=AsyncMock(token=None)),
    )


class SlowFetches:
    """Replace the fetch with a slow one, and count how many run at once."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.started = self.most = self._running = 0
        self._count = threading.Lock()
        monkeypatch.setattr(BareOntologyRepository, "fetch", lambda _repo, **_options: self._run())

    def _run(self) -> bool:
        with self._count:
            self.started += 1
            self._running += 1
            self.most = max(self.most, self._running)
        time.sleep(0.2)
        with self._count:
            self._running -= 1
        return False


@pytest.mark.asyncio
@pytest.mark.parametrize(("same_project", "at_once"), [(True, 1), (False, 2)])
async def test_only_syncs_of_different_projects_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, same_project: bool, at_once: int
) -> None:
    fetches = SlowFetches(monkeypatch)
    git = BareGitRepositoryService(str(tmp_path))
    first = uuid4()
    projects = [first, first if same_project else uuid4()]
    for project_id in projects:
        assert git.get_repository(project_id).repo.is_bare  # Creates it on first use.

    await asyncio.gather(
        *(
            sync_github_project(
                GitHubIntegration(project_id=project_id, default_branch="main"),
                "token",
                git,
                AsyncMock(),
            )
            for project_id in projects
        )
    )

    assert fetches.most == at_once


@pytest.mark.asyncio
async def test_a_cancelled_sync_still_keeps_the_next_one_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker cancels a job at its time limit. The thread that moves data goes on."""
    fetches = SlowFetches(monkeypatch)
    git = BareGitRepositoryService(str(tmp_path))
    project_id = uuid4()
    assert git.get_repository(project_id).repo.is_bare  # Creates it on first use.

    def sync() -> Awaitable[object]:
        integration = GitHubIntegration(project_id=project_id, default_branch="main")
        return sync_github_project(integration, "token", git, AsyncMock())

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(sync(), 0.05)
    # A second one gives up while it waits its turn, and must hand the turn on.
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(sync(), 0.05)
    await asyncio.wait_for(sync(), 5)

    assert (fetches.started, fetches.most) == (2, 1)


@pytest.mark.asyncio
async def test_success_clears_a_fault_stored_after_the_row_was_loaded(
    real_db_session: AsyncSession, tmp_path: Path
) -> None:
    db = real_db_session
    project_id: UUID = uuid4()
    git = BareGitRepositoryService(str(tmp_path / "repos"))
    git.initialize_repository(project_id, b"<urn:a> <urn:b> <urn:c> .\n", "ontology.ttl")
    mirror = tmp_path / "mirror.git"
    pygit2.init_repository(str(mirror), bare=True)
    git.get_repository(project_id).repo.remotes.create("origin", str(mirror))
    db.add(Project(id=project_id, name="Mirror", owner_id="owner"))
    await db.flush()
    db.add(GitHubIntegration(project_id=project_id, repo_owner="org", repo_name="repo"))
    await db.commit()
    try:
        row = select(GitHubIntegration).where(GitHubIntegration.project_id == project_id)
        async with AsyncSession(db.bind, expire_on_commit=False) as waiting:
            integration = (await waiting.scalars(row)).one()
            await waiting.commit()
            await db.execute(
                update(GitHubIntegration)
                .where(GitHubIntegration.project_id == project_id)
                .values(sync_status="error", sync_error="Failed to fetch from remote")
            )
            await db.commit()

            result = await sync_github_project(integration, "token", git, waiting)

        assert result["status"] == "pushed"
        stored = (await db.scalars(row.execution_options(populate_existing=True))).one()
        assert (stored.sync_status, stored.sync_error) == ("idle", None)
    finally:
        await db.rollback()
        await db.execute(delete(Project).where(Project.id == project_id))
        await db.commit()
