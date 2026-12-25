"""HTTP proofs, with real PostgreSQL, that a number the database cannot hold answers 422."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.core.auth import CurrentUser, get_current_user, get_current_user_optional
from ontokit.core.database import get_db
from ontokit.main import app
from ontokit.models.lint import LintRun
from ontokit.models.project import Project, ProjectMember
from ontokit.schemas.pull_request import PRSettingsUpdate

PULL_REQUESTS = "/projects/{id}/pull-requests"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "largest"),
    [
        ("/projects?skip={n}", 2**63 - 1),
        (f"{PULL_REQUESTS}?skip={{n}}", 2**63 - 1),
        ("/search?q=a&offset={n}", 2**63 - 1),
        ("/notifications?skip={n}", 2**63 - 1),
        ("/projects/{id}/lint/runs?skip={n}", 2**63 - 1),
        ("/projects/{id}/lint/issues?skip={n}", 2**63 - 1),
        ("/projects/{id}/duplicate-check/distinct-decisions?skip={n}", 2**63 - 1),
        (f"{PULL_REQUESTS}/{{n}}", 2**31 - 1),
        (f"{PULL_REQUESTS}/{{n}}/reviews", 2**31 - 1),
        (f"{PULL_REQUESTS}/{{n}}/comments", 2**31 - 1),
        (f"{PULL_REQUESTS}/{{n}}/commits", 2**31 - 1),
        (f"{PULL_REQUESTS}/{{n}}/diff", 2**31 - 1),
    ],
)
async def test_out_of_range_number_is_the_callers_error(
    real_db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, path: str, largest: int
) -> None:
    project_id = uuid4()
    real_db_session.add(Project(id=project_id, name="Range", owner_id="owner", is_public=True))
    await real_db_session.flush()
    real_db_session.add(ProjectMember(project_id=project_id, user_id="owner", role="owner"))
    # The issue list reads its rows only once a run has completed.
    real_db_session.add(LintRun(project_id=project_id, status="completed"))
    await real_db_session.commit()
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, request_db)
    monkeypatch.setitem(app.dependency_overrides, get_current_user_optional, lambda: None)
    owner = CurrentUser(id="owner", name="Owner")
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: owner)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test/api/v1",
        ) as client:
            held = await client.get(path.format(id=project_id, n=largest))
            beyond = await client.get(path.format(id=project_id, n=largest + 1))
    finally:
        await real_db_session.execute(delete(Project).where(Project.id == project_id))
        await real_db_session.commit()

    assert held.status_code in (200, 404), held.text
    assert beyond.status_code == 422, beyond.text


def test_required_approvals_stay_within_the_column() -> None:
    assert PRSettingsUpdate(pr_approval_required=2**31 - 1).pr_approval_required == 2**31 - 1
    with pytest.raises(ValidationError):
        PRSettingsUpdate(pr_approval_required=2**31)
