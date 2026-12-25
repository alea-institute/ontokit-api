"""HTTP proofs, with real PostgreSQL, that text with a NUL character answers 422."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import Request
from sqlalchemy import delete, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.core.auth import CurrentUser, get_current_user, get_current_user_optional
from ontokit.core.database import get_db
from ontokit.main import app, unstorable_text_handler
from ontokit.models.project import Project, ProjectMember

NUL = "a\x00b"


class Api:
    def __init__(self, client: httpx.AsyncClient, project_id: UUID) -> None:
        self.client = client
        self.project_id = project_id


@pytest_asyncio.fixture
async def api(real_db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Api]:
    project_id = uuid4()
    owner = CurrentUser(id=f"owner-{project_id.hex}", name="Owner", email="o@example.test")
    project = Project(id=project_id, name="NUL", owner_id=owner.id, is_public=True)
    project.members.append(ProjectMember(user_id=owner.id, role="owner"))
    real_db_session.add(project)
    await real_db_session.commit()
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, request_db)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: owner)
    monkeypatch.setitem(app.dependency_overrides, get_current_user_optional, lambda: owner)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test/api/v1",
    )
    yield Api(client, project_id)
    await client.aclose()
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.owner_id == owner.id))
    await real_db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "options"),
    [
        ("POST", "/projects", {"json": {"name": NUL}}),
        ("GET", "/projects", {"params": {"search": NUL}}),
        ("PATCH", "/projects/{id}", {"json": {"description": NUL}}),
        ("PUT", "/projects/{id}/branch-preference", {"params": {"branch": NUL}}),
        ("GET", "/projects/{id}/analytics/entity/http://example.test/%00/history", {}),
    ],
)
async def test_nul_text_is_the_callers_error(
    api: Api, method: str, path: str, options: dict[str, dict[str, str]]
) -> None:
    response = await api.client.request(
        method,
        path.format(id=api.project_id),
        json=options.get("json"),
        params=options.get("params"),
    )

    assert response.status_code == 422
    assert "NUL" in response.json()["detail"]
    after = await api.client.get(f"/projects/{api.project_id}")
    assert after.status_code == 200


@pytest.mark.asyncio
async def test_other_database_errors_stay_server_errors(real_db_session: AsyncSession) -> None:
    with pytest.raises(DBAPIError) as failure:
        await real_db_session.execute(text("SELECT 1 / 0"))

    with pytest.raises(DBAPIError):
        await unstorable_text_handler(Request({"type": "http"}), failure.value)
