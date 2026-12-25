"""PostgreSQL proofs that a suggestion and its pull request get one consistent decision."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.core.auth import CurrentUser
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import PRStatus, PullRequest
from ontokit.models.suggestion_outcome import SuggestionOutcome
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.schemas.suggestion import SuggestionRejectRequest, SuggestionRequestChangesRequest
from ontokit.services.branch_lock import branch_write_lock
from ontokit.services.pull_request_service import PullRequestService
from ontokit.services.suggestion_service import SuggestionService

BRANCH = "suggest/topic"
SESSION = "decision-session"
REVIEWER = CurrentUser(id="reviewer", name="Reviewer", email="r@example.test", roles=[])


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    project = Project(id=result, name="Decisions", owner_id="owner")
    project.members = [
        ProjectMember(user_id="reviewer", role="editor"),
        ProjectMember(user_id="author", role="suggester"),
    ]
    real_db_session.add(project)
    await real_db_session.commit()
    try:
        yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == result))
        await real_db_session.commit()


async def _submit(db: AsyncSession, project_id: UUID) -> None:
    row = PullRequest(
        project_id=project_id,
        pr_number=1,
        title="Topic",
        source_branch=BRANCH,
        target_branch="main",
        author_id="author",
        status=PRStatus.OPEN.value,
    )
    db.add(row)
    await db.flush()
    await _add_session(db, project_id, status="submitted", pr_id=row.id, pr_number=1)


async def _add_session(db: AsyncSession, project_id: UUID, **values: object) -> None:
    db.add(
        SuggestionSession(
            project_id=project_id,
            session_id=SESSION,
            branch=BRANCH,
            user_id="author",
            beacon_token="synthetic-test-token",
            changes_count=1,
            **values,
        )
    )
    await db.commit()
    db.expunge_all()


async def _state(db: AsyncSession, project_id: UUID) -> tuple[str, str]:
    await db.rollback()
    row = (
        await db.execute(
            select(SuggestionSession.status, PullRequest.status)
            .join(PullRequest, PullRequest.id == SuggestionSession.pr_id)
            .where(SuggestionSession.project_id == project_id)
        )
    ).one()
    return row[0], row[1]


async def _decide(db: AsyncSession, project_id: UUID, action: str) -> None:
    service = SuggestionService(db, MagicMock())
    if action == "dismiss":
        await service.dismiss(project_id, SESSION, REVIEWER)
    elif action == "reject":
        await service.reject(project_id, SESSION, SuggestionRejectRequest(reason="No"), REVIEWER)
    else:
        await service.request_changes(
            project_id, SESSION, SuggestionRequestChangesRequest(feedback="Fix"), REVIEWER
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(("action", "status"), [("dismiss", "discarded"), ("reject", "rejected")])
async def test_refusal_closes_the_pull_request(
    real_db_session: AsyncSession,
    project_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    status: str,
) -> None:
    await _submit(real_db_session, project_id)
    mirror = AsyncMock(side_effect=RuntimeError("synthetic GitHub outage"))
    monkeypatch.setattr(PullRequestService, "_sync_pull_request_to_github", mirror)

    await _decide(real_db_session, project_id, action)

    assert await _state(real_db_session, project_id) == (status, "closed")
    mirror.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["dismiss", "reject", "request_changes"])
async def test_decision_cannot_contradict_a_merge_in_progress(
    real_db_session: AsyncSession, project_id: UUID, action: str
) -> None:
    await _submit(real_db_session, project_id)
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)
    async with sessions() as merger, sessions() as reviewer:
        async with branch_write_lock(merger, project_id, BRANCH):
            decision = asyncio.create_task(_decide(reviewer, project_id, action))
            await asyncio.sleep(0.3)
            row = await merger.scalar(
                select(PullRequest).where(PullRequest.project_id == project_id)
            )
            assert row is not None
            row.status = PRStatus.MERGED.value
            await merger.commit()
        with pytest.raises(HTTPException) as refused:
            await asyncio.wait_for(decision, timeout=5)

    assert refused.value.status_code == 400
    assert await _state(real_db_session, project_id) == ("submitted", "merged")


@pytest.mark.asyncio
async def test_only_one_of_two_simultaneous_refusals_counts(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    await _add_session(real_db_session, project_id, status="submitted")
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)
    async with sessions() as first, sessions() as second:
        # Both reviewers wait on the lock with the submitted state already read.
        async with branch_write_lock(real_db_session, project_id, BRANCH):
            tasks = [
                asyncio.create_task(_decide(first, project_id, "dismiss")),
                asyncio.create_task(_decide(second, project_id, "reject")),
            ]
            await asyncio.sleep(0.3)
            await real_db_session.commit()
        results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)

    assert [type(result) for result in results].count(HTTPException) == 1
    outcomes = await real_db_session.scalar(
        select(func.count())
        .select_from(SuggestionOutcome)
        .where(SuggestionOutcome.project_id == project_id)
    )
    assert outcomes == 1


@pytest.mark.asyncio
async def test_anonymous_discard_spares_a_submission_in_progress(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    await _add_session(real_db_session, project_id, status="active", is_anonymous=True)
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)
    git = MagicMock()
    async with sessions() as submitter, sessions() as visitor:
        async with branch_write_lock(submitter, project_id, BRANCH):
            discard = asyncio.create_task(
                SuggestionService(visitor, git).discard_anonymous(project_id, SESSION, SESSION)
            )
            await asyncio.sleep(0.3)
            row = await submitter.scalar(
                select(SuggestionSession).where(SuggestionSession.project_id == project_id)
            )
            assert row is not None
            row.status = "submitted"
            await submitter.commit()
        with pytest.raises(HTTPException) as refused:
            await asyncio.wait_for(discard, timeout=5)

    assert refused.value.status_code == 400
    git.delete_branch.assert_not_called()
