"""PostgreSQL proofs that GitHub IDs beyond 32 bits do not break mirroring."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.core.auth import CurrentUser
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import (
    GitHubIntegration,
    PullRequest,
    PullRequestComment,
    PullRequestReview,
)
from ontokit.schemas.pull_request import CommentCreate, ReviewCreate
from ontokit.services.github_service import GitHubComment, GitHubReview
from ontokit.services.pull_request_service import PullRequestService

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
SMALL_ID = 1_234_567
LARGE_ID = 3_456_789_012
IDS = pytest.mark.parametrize("github_id", [SMALL_ID, LARGE_ID], ids=["small", "large"])


@pytest_asyncio.fixture
async def projects(real_db_session: AsyncSession) -> AsyncIterator[list[UUID]]:
    """Two projects that mirror the same GitHub pull request."""
    ids = [uuid4(), uuid4()]
    for project_id in ids:
        project = Project(id=project_id, name="Mirror", owner_id=OWNER.id)
        project.members.append(ProjectMember(user_id=OWNER.id, role="owner"))
        real_db_session.add(project)
        await real_db_session.flush()
        real_db_session.add_all(
            [
                GitHubIntegration(
                    project_id=project_id, repo_owner="org", repo_name="repo", sync_enabled=True
                ),
                PullRequest(
                    project_id=project_id,
                    pr_number=1,
                    title="Mirrored",
                    source_branch="feature",
                    target_branch="main",
                    author_id=OWNER.id,
                    github_pr_number=42,
                ),
            ]
        )
    await real_db_session.commit()
    try:
        yield ids
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id.in_(ids)))
        await real_db_session.commit()


def _service(db: AsyncSession, github_id: int) -> PullRequestService:
    now = datetime.now(UTC)
    github = MagicMock(
        create_comment=AsyncMock(return_value=GitHubComment(github_id, "owner", "Note", now, now)),
        create_review=AsyncMock(return_value=GitHubReview(github_id, "owner", "X", "Note", now)),
    )
    service = PullRequestService(db, git_service=MagicMock(), github_service=github)
    service._get_github_token = AsyncMock(  # type: ignore[method-assign]
        return_value=(MagicMock(repo_owner="org", repo_name="repo"), "token")
    )
    service._verified_stored_github_pr = AsyncMock(  # type: ignore[method-assign]
        return_value=MagicMock(number=42)
    )
    return service


async def _deliver(service: PullRequestService, project_id: UUID, github_id: int) -> None:
    review: dict[str, Any] = {
        "id": github_id,
        "state": "commented",
        "body": "Note",
        "user": {"login": "octocat"},
    }
    await service.handle_github_review_webhook(project_id, "submitted", review, {"number": 42})


async def _reviewers(db: AsyncSession, project_id: UUID) -> list[str]:
    await db.rollback()
    rows = await db.scalars(
        select(PullRequestReview.reviewer_id)
        .join(PullRequest)
        .where(PullRequest.project_id == project_id)
    )
    return list(rows)


@IDS
@pytest.mark.asyncio
async def test_mirrored_comment_is_saved(
    real_db_session: AsyncSession, projects: list[UUID], github_id: int
) -> None:
    service = _service(real_db_session, github_id)

    result = await service.create_comment(projects[0], 1, CommentCreate(body="Note"), OWNER)

    assert result.github_comment_id == (github_id if github_id == SMALL_ID else None)
    saved = await real_db_session.scalars(
        select(PullRequestComment.body)
        .join(PullRequest)
        .where(PullRequest.project_id == projects[0])
    )
    assert list(saved) == ["Note"]


@IDS
@pytest.mark.asyncio
async def test_webhook_echo_of_a_local_review_is_ignored(
    real_db_session: AsyncSession, projects: list[UUID], github_id: int
) -> None:
    service = _service(real_db_session, github_id)
    await service.create_review(
        projects[0], 1, ReviewCreate(status="commented", body="Note"), OWNER
    )

    await _deliver(service, projects[0], github_id)

    assert await _reviewers(real_db_session, projects[0]) == [OWNER.id]


@IDS
@pytest.mark.asyncio
async def test_webhook_echo_can_arrive_before_the_local_review_is_saved(
    real_db_session: AsyncSession, projects: list[UUID], github_id: int
) -> None:
    service = _service(real_db_session, github_id)
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)
    created = service.github_service.create_review.return_value  # type: ignore[attr-defined]

    async def echo_first(**_kwargs: object) -> GitHubReview:
        async with sessions() as db:
            await _deliver(_service(db, github_id), projects[0], github_id)
        return created

    service.github_service.create_review = echo_first  # type: ignore[method-assign,assignment]
    await service.create_review(
        projects[0], 1, ReviewCreate(status="commented", body="Note"), OWNER
    )

    assert await _reviewers(real_db_session, projects[0]) == [OWNER.id]


@IDS
@pytest.mark.asyncio
async def test_redelivered_review_is_recorded_once_in_each_project(
    real_db_session: AsyncSession, projects: list[UUID], github_id: int
) -> None:
    service = _service(real_db_session, github_id)
    for project_id in projects:
        await _deliver(service, project_id, github_id)
        await _deliver(service, project_id, github_id)

    for project_id in projects:
        assert await _reviewers(real_db_session, project_id) == ["github:octocat"]
