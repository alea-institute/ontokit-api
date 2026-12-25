"""HTTP proofs, with real PostgreSQL, that an unstorable branch preference answers 422."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.core.auth import CurrentUser, get_current_user
from ontokit.core.database import get_db
from ontokit.main import app
from ontokit.models.project import Project, ProjectMember


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("branch", "status", "stored"),
    [
        ("b" * 255, 204, "b" * 255),
        ("b" * 256, 422, "before"),
        ("a\x00b", 422, "before"),
        ("", 204, ""),
    ],
    ids=["longest", "too-long", "null-character", "empty"],
)
async def test_branch_preference_accepts_what_the_column_holds(
    real_db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    branch: str,
    status: int,
    stored: str,
) -> None:
    db, project_id = real_db_session, uuid4()
    project = Project(id=project_id, name="Preference", owner_id="owner")
    project.members.append(ProjectMember(user_id="owner", role="owner", preferred_branch="before"))
    db.add(project)
    await db.commit()
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session

    owner = CurrentUser(id="owner", name="Owner")
    monkeypatch.setitem(app.dependency_overrides, get_db, request_db)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: owner)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test/api/v1",
        ) as client:
            response = await client.put(
                f"/projects/{project_id}/branch-preference", params={"branch": branch}
            )
        saved = await db.scalar(
            select(ProjectMember.preferred_branch).where(ProjectMember.project_id == project_id)
        )
    finally:
        await db.rollback()
        await db.execute(delete(Project).where(Project.id == project_id))
        await db.commit()

    assert response.status_code == status, response.text
    assert saved == stored
