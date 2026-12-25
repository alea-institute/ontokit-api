"""PostgreSQL proof that listing suggestions costs the same for one as for many."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import delete, event
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.models.project import Project
from ontokit.models.pull_request import PullRequest
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.services.suggestion_service import SuggestionService


@pytest.mark.asyncio
async def test_listing_reads_every_pull_request_at_once(real_db_session: AsyncSession) -> None:
    db, project_id, start = real_db_session, uuid4(), datetime.now(UTC)
    db.add(Project(id=project_id, name="Mine", owner_id="owner", is_public=True))
    await db.flush()
    for number in range(1, 6):
        pr = PullRequest(
            id=uuid4(),
            project_id=project_id,
            pr_number=number,
            title="Suggestion",
            source_branch=f"suggest/{number}",
            target_branch="main",
            author_id="writer",
            status="merged",
            github_pr_url=f"https://example.test/{number}",
        )
        db.add(pr)
        await db.flush()
        db.add(
            SuggestionSession(
                project_id=project_id,
                user_id="writer",
                session_id=f"{number}-{project_id.hex}",
                branch=f"suggest/{number}",
                beacon_token="synthetic-test-token",
                changes_count=1,
                status="merged",
                pr_id=pr.id,
                pr_number=number,
                last_activity=start - timedelta(minutes=number),
            )
        )
    await db.commit()
    db.expunge_all()
    statements: list[str] = []

    def record(_connection: object, _cursor: object, statement: str, *_rest: object) -> None:
        statements.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        writer = CurrentUser(id="writer", name="Writer", email="writer@example.test")
        listed = await SuggestionService(db, MagicMock()).list_sessions(project_id, writer)
    finally:
        event.remove(engine, "before_cursor_execute", record)
        await db.rollback()
        await db.execute(delete(Project).where(Project.id == project_id))
        await db.commit()

    assert [item.pr_url for item in listed.items] == [
        f"https://example.test/{number}" for number in range(1, 6)
    ]
    assert len(statements) == 2
