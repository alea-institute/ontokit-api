"""PostgreSQL proofs that owners can see a stopped GitHub sync and restart it."""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import GitHubIntegration
from ontokit.schemas.pull_request import GitHubIntegrationUpdate
from ontokit.services.pull_request_service import PullRequestService

OWNER = CurrentUser(id="owner", email="owner@example.test", name="Owner", username="o", roles=[])
CONFLICT = "Conflicting files: ontology.ttl"


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    real_db_session.add(Project(id=result, name="Sync status", owner_id="owner"))
    await real_db_session.flush()
    real_db_session.add(ProjectMember(project_id=result, user_id="owner", role="owner"))
    real_db_session.add(
        GitHubIntegration(
            project_id=result,
            repo_owner="org",
            repo_name="repo",
            sync_enabled=True,
            sync_status="conflict",
            sync_error=CONFLICT,
        )
    )
    await real_db_session.commit()
    try:
        yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == result))
        await real_db_session.commit()


@pytest.mark.asyncio
async def test_stopped_sync_is_reported(real_db_session: AsyncSession, project_id: UUID) -> None:
    service = PullRequestService(real_db_session, git_service=MagicMock())

    response = await service.get_github_integration(project_id, OWNER)

    assert response is not None
    assert (response.sync_status, response.sync_error) == ("conflict", CONFLICT)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"sync_enabled": True}, ("idle", None)),
        ({"default_branch": "release"}, ("idle", None)),
        # Unrelated edits must not restart a sync that still needs attention.
        ({"default_branch": "main"}, ("conflict", CONFLICT)),
        ({"sync_enabled": False}, ("conflict", CONFLICT)),
    ],
)
async def test_owner_restarts_a_conflicted_sync(
    real_db_session: AsyncSession,
    project_id: UUID,
    change: dict[str, object],
    expected: tuple[str, str | None],
) -> None:
    service = PullRequestService(real_db_session, git_service=MagicMock())

    response = await service.update_github_integration(
        project_id, GitHubIntegrationUpdate.model_validate(change), OWNER
    )

    assert (response.sync_status, response.sync_error) == expected
    row = await real_db_session.scalar(
        select(GitHubIntegration)
        .where(GitHubIntegration.project_id == project_id)
        .execution_options(populate_existing=True)
    )
    assert row is not None
    assert (row.sync_status, row.sync_error) == expected
