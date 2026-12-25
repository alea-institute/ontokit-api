"""PostgreSQL and git proof that an objection stops an approval already on its way."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.notification import Notification
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import PullRequest
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.services import suggestion_service
from ontokit.services.branch_lock import branch_write_lock
from ontokit.services.pull_request_service import PullRequestService
from ontokit.services.suggestion_service import SYSTEM_AUTO_ACCEPT_ACTOR, SuggestionService

ONTOLOGY = b"<http://example.test/A> a <http://www.w3.org/2002/07/owl#Class> .\n"
REVIEWER = CurrentUser(id="reviewer", name="Reviewer", email="r@example.test")
SYSTEM = CurrentUser(id=SYSTEM_AUTO_ACCEPT_ACTOR, name="System", email=None)


@pytest.mark.asyncio
@pytest.mark.parametrize("current", ["changes-requested", "active"])
@pytest.mark.parametrize("actor", [REVIEWER, SYSTEM], ids=["reviewer", "auto-accept"])
async def test_approval_rechecks_the_suggestion_before_merging(
    real_db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    current: str,
    actor: CurrentUser,
) -> None:
    """``active`` is a contributor who is editing again after the objection."""
    db, project_id, branch = real_db_session, uuid4(), f"suggest/{uuid4().hex[:8]}"
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, ONTOLOGY, "ontology.ttl")
    git.create_branch(project_id, branch, "main")
    git.commit_changes(project_id, ONTOLOGY * 2, "ontology.ttl", "Edit", branch_name=branch)
    session_id = f"s-{project_id.hex}"
    db.add(Project(id=project_id, name="Race", owner_id="owner"))
    await db.flush()
    pr = PullRequest(
        id=uuid4(),
        project_id=project_id,
        pr_number=1,
        title="Suggestion",
        source_branch=branch,
        target_branch="main",
        author_id="writer",
        status="open",
    )
    db.add_all([pr, ProjectMember(project_id=project_id, user_id="reviewer", role="editor")])
    await db.flush()
    db.add(
        SuggestionSession(
            project_id=project_id,
            user_id="writer",
            session_id=session_id,
            branch=branch,
            beacon_token="synthetic-test-token",
            changes_count=1,
            status="submitted",
            pr_id=pr.id,
            pr_number=1,
        )
    )
    await db.commit()
    before = git.get_repository(project_id).get_branch_commit_hash("main")
    monkeypatch.setattr(
        suggestion_service,
        "get_pull_request_service",
        lambda session: PullRequestService(session, git),
    )
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)

    async def approve() -> None:
        async with sessions() as other:
            service = SuggestionService(other, git)
            project = await service._get_project(project_id)
            await service._approve_unchecked(session_id, actor, project, actor.id)

    try:
        with patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)):
            async with branch_write_lock(db, project_id, branch):
                approval = asyncio.create_task(approve())
                # The approval passes its first check, then waits for the branch.
                await asyncio.sleep(0.5)
                assert not approval.done()
                await db.execute(
                    update(SuggestionSession)
                    .where(SuggestionSession.project_id == project_id)
                    .values(status=current)
                )
                await db.commit()
            with pytest.raises(HTTPException) as refused:
                await asyncio.wait_for(approval, timeout=20)

        assert refused.value.status_code == 400
        assert refused.value.detail == f"Session is {current}, cannot approve"
        assert git.get_repository(project_id).get_branch_commit_hash("main") == before
        states = (
            await db.execute(
                select(SuggestionSession.status, PullRequest.status)
                .join(PullRequest, PullRequest.id == SuggestionSession.pr_id)
                .where(SuggestionSession.project_id == project_id)
            )
        ).one()
        assert tuple(states) == (current, "open")
        told = await db.scalars(
            select(Notification.type).where(Notification.project_id == project_id)
        )
        assert told.all() == []
    finally:
        await db.rollback()
        await db.execute(delete(Notification).where(Notification.project_id == project_id))
        await db.execute(delete(Project).where(Project.id == project_id))
        await db.commit()
