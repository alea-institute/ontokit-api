"""HTTP proof, with real PostgreSQL and git, that one landed edit counts once."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.api.routes import analytics
from ontokit.core.auth import CurrentUser, get_current_user_optional
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.services.change_history_reconciler import ChangeHistoryReconciler

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
START = b"<http://example.test/A> a <http://www.w3.org/2002/07/owl#Class> .\n"
ADDED = b"<http://example.test/B> a <http://www.w3.org/2002/07/owl#Class> .\n"


@pytest.mark.asyncio
async def test_work_merged_from_a_branch_counts_once(
    real_db_session: AsyncSession, tmp_path: Path
) -> None:
    project_id = uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, START, "ontology.ttl")
    real_db_session.add(Project(id=project_id, name="Activity", owner_id="owner"))
    await real_db_session.flush()
    real_db_session.add(ProjectMember(project_id=project_id, user_id="owner", role="owner"))
    await real_db_session.commit()
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)

    async def record(branch: str) -> None:
        async with sessions() as db:
            await ChangeHistoryReconciler(db, git).reconcile_branch(project_id, branch)

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    app = FastAPI()
    app.include_router(analytics.router, prefix="/projects")
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_current_user_optional] = lambda: OWNER
    base = f"/projects/{project_id}/analytics"
    try:
        await record("main")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            with patch("ontokit.api.routes.analytics.get_git_service", return_value=git):
                before = (await client.get(f"{base}/activity")).json()["total_events"]

                git.create_branch(project_id, "topic", "main")
                git.commit_changes(
                    project_id, START + ADDED, "ontology.ttl", "Add B", branch_name="topic"
                )
                await record("topic")
                git.merge_branch(project_id, "topic", "main", "Merge branch 'topic'")
                await record("main")

                activity = (await client.get(f"{base}/activity")).json()
                hot = (await client.get(f"{base}/hot-entities")).json()
                people = (await client.get(f"{base}/contributors")).json()
    finally:
        await real_db_session.execute(delete(Project).where(Project.id == project_id))
        await real_db_session.commit()

    assert activity["total_events"] == before + 1
    assert sum(day["count"] for day in activity["daily_counts"]) == before + 1
    assert [h["edit_count"] for h in hot if h["entity_iri"].endswith("/B")] == [1]
    assert sum(person["total_count"] for person in people) == before + 1
