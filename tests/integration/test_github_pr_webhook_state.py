"""PostgreSQL proofs that GitHub webhooks update the right local record, once."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.models.project import Project
from ontokit.models.pull_request import (
    GitHubIntegration,
    PRStatus,
    PullRequest,
    PullRequestReview,
)
from ontokit.services.branch_lock import branch_write_lock
from ontokit.services.pull_request_service import PullRequestService

MERGED_AT = datetime(2026, 12, 1, tzinfo=UTC)
REVIEW = {"id": 7, "state": "commented", "body": "Note", "user": {"login": "octocat"}}


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    real_db_session.add(Project(id=result, name="Webhook state", owner_id="owner"))
    await real_db_session.flush()
    real_db_session.add(
        GitHubIntegration(project_id=result, repo_owner="org", repo_name="repo", sync_enabled=True)
    )
    await real_db_session.commit()
    try:
        yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == result))
        await real_db_session.commit()


async def _add(
    db: AsyncSession, project_id: UUID, number: int, status: PRStatus, **values: object
) -> UUID:
    row = PullRequest(
        project_id=project_id,
        pr_number=number,
        title="Topic",
        source_branch="topic",
        target_branch="main",
        author_id="owner",
        status=status.value,
        github_pr_number=42,
        **values,
    )
    db.add(row)
    await db.commit()
    return row.id


async def _state(db: AsyncSession, row_id: UUID) -> tuple[str, datetime | None]:
    await db.rollback()
    row = await db.get(PullRequest, row_id, populate_existing=True)
    assert row is not None
    return row.status, row.merged_at


@pytest.mark.asyncio
@pytest.mark.parametrize("merged", [True, False])
async def test_close_event_does_not_rewrite_a_recorded_merge(
    real_db_session: AsyncSession, project_id: UUID, merged: bool
) -> None:
    row_id = await _add(real_db_session, project_id, 1, PRStatus.MERGED, merged_at=MERGED_AT)

    await PullRequestService(real_db_session).handle_github_pr_webhook(
        project_id, "closed", {"number": 42, "merged": merged}
    )

    assert await _state(real_db_session, row_id) == ("merged", MERGED_AT)


@pytest.mark.asyncio
async def test_close_event_waits_for_a_merge_in_progress(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    row_id = await _add(real_db_session, project_id, 1, PRStatus.OPEN)
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)
    recorded = asyncio.Event()
    async with sessions() as merger, sessions() as webhook:
        commit = webhook.commit

        async def commit_after_the_merge() -> None:
            await recorded.wait()
            await commit()

        webhook.commit = commit_after_the_merge  # type: ignore[method-assign]
        async with branch_write_lock(merger, project_id, "topic"):
            event = asyncio.create_task(
                PullRequestService(webhook).handle_github_pr_webhook(
                    project_id, "closed", {"number": 42, "merged": False}
                )
            )
            await asyncio.sleep(0.3)
            row = await merger.get(PullRequest, row_id)
            assert row is not None
            row.status, row.merged_at = PRStatus.MERGED.value, MERGED_AT
            await merger.commit()
            recorded.set()
        await asyncio.wait_for(event, timeout=5)

    assert await _state(real_db_session, row_id) == ("merged", MERGED_AT)


@pytest.mark.asyncio
async def test_records_sharing_a_number_do_not_break_events(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    """Reused branches could leave two records on one GitHub pull request."""
    earlier = await _add(real_db_session, project_id, 1, PRStatus.CLOSED)
    later = await _add(real_db_session, project_id, 2, PRStatus.OPEN)
    service = PullRequestService(real_db_session)

    await service.handle_github_review_webhook(project_id, "submitted", REVIEW, {"number": 42})
    await service.handle_github_pr_webhook(project_id, "closed", {"number": 42, "merged": True})

    assert (await _state(real_db_session, earlier))[0] == "closed"
    assert (await _state(real_db_session, later))[0] == "merged"
    reviewed = await real_db_session.scalars(
        select(PullRequestReview.pull_request_id).where(
            PullRequestReview.pull_request_id.in_([earlier, later])
        )
    )
    assert list(reviewed) == [later]


@pytest.mark.asyncio
async def test_events_skip_records_from_a_previous_repository(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    row_id = await _add(
        real_db_session,
        project_id,
        1,
        PRStatus.OPEN,
        github_repo_owner="org",
        github_repo_name="previous-repo",
    )

    await PullRequestService(real_db_session).handle_github_pr_webhook(
        project_id, "closed", {"number": 42, "merged": False}
    )

    assert (await _state(real_db_session, row_id))[0] == "open"
