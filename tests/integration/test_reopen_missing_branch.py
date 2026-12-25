"""PostgreSQL and git proofs that a pull request reopens only while its branches exist."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project
from ontokit.models.pull_request import PRStatus, PullRequest
from ontokit.services.pull_request_service import PullRequestService

AUTHOR = CurrentUser(id="author", name="Author", email="author@example.test", roles=[])


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    real_db_session.add(Project(id=result, name="Reopen", owner_id="owner"))
    await real_db_session.flush()
    real_db_session.add(
        PullRequest(
            project_id=result,
            pr_number=1,
            title="Topic",
            source_branch="topic",
            target_branch="release",
            author_id="author",
            status=PRStatus.CLOSED.value,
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
@pytest.mark.parametrize("missing", ["topic", "release", None])
async def test_reopen_needs_both_branches(
    real_db_session: AsyncSession, project_id: UUID, tmp_path: Path, missing: str | None
) -> None:
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, b"# start\n", "ontology.ttl")
    for branch in {"topic", "release"} - {missing}:
        git.create_branch(project_id, branch, "main")
    service = PullRequestService(real_db_session, git)
    service._sync_pull_request_to_github = AsyncMock()  # type: ignore[method-assign]

    if missing is None:
        await service.reopen_pull_request(project_id, 1, AUTHOR)
    else:
        with pytest.raises(HTTPException) as refused:
            await service.reopen_pull_request(project_id, 1, AUTHOR)
        assert refused.value.status_code == 409
        assert missing in refused.value.detail
        service._sync_pull_request_to_github.assert_not_awaited()

    await real_db_session.rollback()
    stored = await real_db_session.scalar(
        select(PullRequest.status).where(PullRequest.project_id == project_id)
    )
    assert stored == ("open" if missing is None else "closed")
