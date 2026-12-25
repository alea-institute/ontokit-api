"""PostgreSQL and git proof that the sweep never speaks in the contributor's name."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.notification import Notification
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import PullRequest
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.services.suggestion_service import SuggestionService

ONTOLOGY = b"<http://example.test/A> a <http://www.w3.org/2002/07/owl#Class> .\n"


@pytest.mark.asyncio
async def test_automatic_resubmission_leaves_no_note_from_the_contributor(
    real_db_session: AsyncSession, tmp_path: Path
) -> None:
    db = real_db_session
    project_id, branch = uuid4(), f"suggest/{uuid4().hex[:8]}"
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, ONTOLOGY, "ontology.ttl")
    git.create_branch(project_id, branch, "main")
    git.commit_changes(
        project_id, ONTOLOGY.replace(b"/A>", b"/B>"), "ontology.ttl", "Edit", branch_name=branch
    )
    db.add(Project(id=project_id, name="Notes", owner_id="owner"))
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
    db.add_all(
        [
            ProjectMember(project_id=project_id, user_id="owner", role="owner"),
            ProjectMember(project_id=project_id, user_id="writer", role="editor"),
            pr,
        ]
    )
    await db.flush()
    db.add(
        SuggestionSession(
            project_id=project_id,
            user_id="writer",
            session_id=f"s-{project_id.hex}",
            branch=branch,
            beacon_token="synthetic-test-token",
            changes_count=1,
            status="active",
            pr_id=pr.id,
            pr_number=1,
            summary="My first note",
            last_activity=datetime.now(UTC) - timedelta(days=30),
        )
    )
    await db.commit()

    try:
        with patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)):
            assert await SuggestionService(db, git).auto_submit_stale_sessions() == 1
        session = (
            await db.execute(
                select(SuggestionSession.status, SuggestionSession.summary).where(
                    SuggestionSession.project_id == project_id
                )
            )
        ).one()
        kinds = (
            await db.scalars(select(Notification.type).where(Notification.project_id == project_id))
        ).all()
        assert tuple(session) == ("auto-submitted", None)
        assert kinds == ["suggestion_auto_submitted"]
    finally:
        await db.rollback()
        await db.execute(delete(Notification).where(Notification.project_id == project_id))
        await db.execute(delete(Project).where(Project.id == project_id))
        await db.commit()
