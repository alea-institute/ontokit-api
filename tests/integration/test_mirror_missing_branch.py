"""A mirror that points at a branch this project lacks says so.

PostgreSQL, git, and the sync are real. A bare repository on disk stands in for
GitHub, so nothing reaches the network.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pygit2
import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit import worker
from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import GitHubIntegration
from ontokit.schemas.pull_request import GitHubIntegrationResponse, GitHubIntegrationUpdate
from ontokit.services import mirror_credential
from ontokit.services.demo_target_authorizer import integration_target_load
from ontokit.services.pull_request_service import PullRequestService

ONTOLOGY = b"<http://example.test/A> a <http://www.w3.org/2002/07/owl#Class> .\n"
OWNER = CurrentUser(id="owner", name="Owner")


@pytest_asyncio.fixture
async def project_id(
    real_db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[UUID]:
    monkeypatch.setattr(
        mirror_credential, "resolve_mirror_credential", AsyncMock(return_value="local-token")
    )
    project = Project(id=uuid4(), name="Mirror", owner_id="owner")
    project.members.append(ProjectMember(user_id="owner", role="owner"))
    identity = project.id
    real_db_session.add(project)
    await real_db_session.flush()
    real_db_session.add(
        GitHubIntegration(
            project_id=identity,
            repo_owner="org",
            repo_name="repo",
            default_branch="main",
            sync_enabled=True,
        )
    )
    await real_db_session.commit()
    yield identity
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == identity))
    await real_db_session.commit()


@pytest.mark.asyncio
async def test_moving_the_mirror_to_a_missing_branch_is_reported_until_it_exists(
    real_db_session: AsyncSession, tmp_path: Path, project_id: UUID
) -> None:
    db, git = real_db_session, BareGitRepositoryService(str(tmp_path / "repos"))
    git.initialize_repository(project_id, ONTOLOGY, "ontology.ttl")
    github = pygit2.init_repository(str(tmp_path / "github.git"), bare=True)
    git.get_repository(project_id).repo.remotes.create("origin", str(tmp_path / "github.git"))
    service = PullRequestService(db, git)

    async def move(branch: str) -> None:
        await service.update_github_integration(
            project_id, GitHubIntegrationUpdate(default_branch=branch), OWNER
        )

    async def sync() -> GitHubIntegrationResponse:
        await db.rollback()
        integration = await db.scalar(
            select(GitHubIntegration)
            .options(integration_target_load())
            .where(GitHubIntegration.project_id == project_id)
            .execution_options(populate_existing=True)
        )
        assert integration is not None
        with patch("ontokit.services.github_sync.enqueue_change_history", AsyncMock()):
            await worker.sync_github_integration(db, integration, git)
        response = await service.get_github_integration(project_id, OWNER)
        assert response is not None
        return response

    working = await sync()
    assert working.sync_status == "idle"
    await move("release")

    missing = await sync()

    assert "refs/heads/release" not in github.references
    assert missing.sync_status == "error"
    assert missing.sync_error == (
        'Nothing was sent to GitHub, because this project has no branch "release". '
        "Create it, or choose another branch in the GitHub settings."
    )
    assert missing.last_sync_at == working.last_sync_at  # Nothing was synced since.

    git.create_branch(project_id, "release", "main")
    created = await sync()

    assert (created.sync_status, created.sync_error) == ("idle", None)
    assert "refs/heads/release" in github.references
