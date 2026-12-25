"""PostgreSQL proofs that an objection holds no row lock while it calls GitHub."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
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
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.schemas.pull_request import CommentCreate, ReviewCreate
from ontokit.services.github_service import GitHubComment, GitHubReview
from ontokit.services.pull_request_service import PullRequestService

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
GITHUB_ID = 1_234_567
NOW = datetime(2026, 12, 25, tzinfo=UTC)
# A webhook that nothing blocks lands in milliseconds.
WEBHOOK_SECONDS = 2
# Nothing in the application breaks the deadlock, so the test must.
DEADLOCK_SECONDS = 10

Act = Callable[[PullRequestService, UUID], Awaitable[object]]


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    """A mirrored suggestion pull request whose auto-accept clock runs."""
    result = uuid4()
    project = Project(id=result, name="Lock order", owner_id=OWNER.id)
    project.members.append(ProjectMember(user_id=OWNER.id, role="owner"))
    real_db_session.add(project)
    await real_db_session.flush()
    pr = PullRequest(
        project_id=result,
        pr_number=1,
        title="Suggestion",
        source_branch="suggest/one",
        target_branch="main",
        author_id="contributor",
        github_pr_number=42,
    )
    real_db_session.add_all(
        [
            pr,
            GitHubIntegration(
                project_id=result, repo_owner="org", repo_name="repo", sync_enabled=True
            ),
        ]
    )
    await real_db_session.flush()
    real_db_session.add(
        SuggestionSession(
            project_id=result,
            user_id="contributor",
            session_id=f"s-{result.hex[:12]}",
            branch="suggest/one",
            status="submitted",
            pr_id=pr.id,
            pr_number=1,
            beacon_token="synthetic",
            auto_accept_after=datetime.now(UTC) + timedelta(days=7),
        )
    )
    await real_db_session.commit()
    try:
        yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == result))
        await real_db_session.commit()


def _service(db: AsyncSession, github: MagicMock) -> PullRequestService:
    service = PullRequestService(db, git_service=MagicMock(), github_service=github)
    service._get_github_token = AsyncMock(  # type: ignore[method-assign]
        return_value=(MagicMock(repo_owner="org", repo_name="repo"), "synthetic")
    )
    service._verified_stored_github_pr = AsyncMock(  # type: ignore[method-assign]
        return_value=MagicMock(number=42)
    )
    return service


async def _review(service: PullRequestService, project_id: UUID, status: str) -> object:
    return await service.create_review(
        project_id,
        1,
        ReviewCreate(status=status, body="Objection"),  # type: ignore[arg-type]
        OWNER,
    )


OBJECTIONS = pytest.mark.parametrize(
    "act",
    [
        pytest.param(lambda s, p: _review(s, p, "changes_requested"), id="changes-requested"),
        pytest.param(lambda s, p: _review(s, p, "commented"), id="comment-review"),
        pytest.param(
            lambda s, p: s.create_comment(p, 1, CommentCreate(body="Objection"), OWNER),
            id="comment",
        ),
    ],
)


async def _assert_objection_recorded(db: AsyncSession, project_id: UUID) -> None:
    await db.rollback()
    clock = (
        await db.execute(
            select(
                SuggestionSession.auto_accept_after, SuggestionSession.auto_accept_halted_at
            ).where(SuggestionSession.project_id == project_id)
        )
    ).one()
    assert clock.auto_accept_after is None
    assert clock.auto_accept_halted_at is not None
    authors = [
        *await db.scalars(
            select(PullRequestReview.reviewer_id)
            .join(PullRequest)
            .where(PullRequest.project_id == project_id)
        ),
        *await db.scalars(
            select(PullRequestComment.author_id)
            .join(PullRequest)
            .where(PullRequest.project_id == project_id)
        ),
    ]
    assert OWNER.id in authors


@OBJECTIONS
@pytest.mark.asyncio
async def test_webhook_lands_while_an_objection_waits_for_github(
    real_db_session: AsyncSession, project_id: UUID, act: Act
) -> None:
    """GitHub delivers its webhook before it answers the call that caused it."""
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)
    webhooks: list[asyncio.Task[None]] = []
    landed: list[bool] = []

    async def webhook() -> None:
        async with sessions() as db:
            await _service(db, MagicMock()).handle_github_review_webhook(
                project_id,
                "submitted",
                {
                    "id": GITHUB_ID,
                    "state": "CHANGES_REQUESTED",
                    "body": "Objection",
                    "user": {"login": "octocat"},
                },
                {"number": 42},
            )

    async def webhook_first() -> None:
        webhooks.append(asyncio.create_task(webhook()))
        done, _ = await asyncio.wait(webhooks, timeout=WEBHOOK_SECONDS)
        landed.append(bool(done))

    async def create_review(**_kwargs: object) -> GitHubReview:
        await webhook_first()
        return GitHubReview(GITHUB_ID, "owner", "CHANGES_REQUESTED", "Objection", NOW)

    async def create_comment(**_kwargs: object) -> GitHubComment:
        await webhook_first()
        return GitHubComment(GITHUB_ID, "owner", "Objection", NOW, NOW)

    github = MagicMock(create_review=create_review, create_comment=create_comment)
    try:
        async with asyncio.timeout(DEADLOCK_SECONDS), sessions() as db:
            await act(_service(db, github), project_id)
        async with asyncio.timeout(DEADLOCK_SECONDS):
            await asyncio.gather(*webhooks)
    finally:
        for task in webhooks:
            task.cancel()
        await asyncio.gather(*webhooks, return_exceptions=True)

    assert landed == [True], "the webhook waited for a lock held across the GitHub call"
    await _assert_objection_recorded(real_db_session, project_id)


@OBJECTIONS
@pytest.mark.asyncio
async def test_objection_halts_auto_accept_when_github_fails(
    real_db_session: AsyncSession, project_id: UUID, act: Act
) -> None:
    failure = AsyncMock(side_effect=RuntimeError("GitHub is down"))
    github = MagicMock(create_review=failure, create_comment=failure)

    async with asyncio.timeout(DEADLOCK_SECONDS):
        await act(_service(real_db_session, github), project_id)

    failure.assert_awaited_once()
    await _assert_objection_recorded(real_db_session, project_id)
