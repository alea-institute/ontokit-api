"""HTTP proofs, with real PostgreSQL and git, that one project's metadata cannot fail a response."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.api.routes import projects
from ontokit.core.auth import CurrentUser, get_current_user, get_current_user_optional
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project
from ontokit.services.project_service import ProjectService

TURTLE = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<{iri}> a owl:Ontology ; rdfs:label "Example" ; rdfs:comment "{comment}" .
"""


class Api:
    def __init__(self, client: httpx.AsyncClient, db: AsyncSession, owner: str) -> None:
        self.client = client
        self.db = db
        self.owner = owner

    async def import_(self, iri: str = "http://example.test/o", comment: str = "c") -> int:
        content = TURTLE.format(iri=iri, comment=comment).encode()
        response = await self.client.post(
            "/projects/import", files={"file": ("o.ttl", content)}, data={"is_public": "false"}
        )
        return response.status_code

    async def listed(self) -> httpx.Response:
        return await self.client.get("/projects", params={"filter": "mine"})


@pytest_asyncio.fixture
async def api(real_db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[Api]:
    owner = f"owner-{uuid4().hex}"
    git = BareGitRepositoryService(str(tmp_path))
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    def service(db: Annotated[AsyncSession, Depends(get_db)]) -> ProjectService:
        return ProjectService(db, git)

    user = CurrentUser(id=owner, name="Owner", email="owner@example.test")
    storage = AsyncMock()
    storage.upload_file.side_effect = lambda name, *_: name
    app = FastAPI()
    app.include_router(projects.router, prefix="/projects")
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[projects.get_service] = service
    app.dependency_overrides[projects.get_storage] = lambda: storage
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_current_user_optional] = lambda: user
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    )
    # The shared job pool would outlive this test's event loop.
    no_pool = AsyncMock(return_value=None)
    with (
        patch.object(projects, "get_arq_pool", no_pool),
        patch("ontokit.api.utils.redis.get_arq_pool", no_pool),
    ):
        yield Api(client, real_db_session, owner)
    await client.aclose()
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.owner_id == owner))
    await real_db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metadata",
    [{"iri": "ftp://example.test/o"}, {"iri": "tag:example.test,2026:o"}, {"comment": "c" * 6000}],
    ids=["ftp-iri", "tag-iri", "long-description"],
)
async def test_import_succeeds_and_the_list_still_loads(api: Api, metadata: dict[str, str]) -> None:
    status = await api.import_(**metadata)
    stored = await api.db.scalar(
        select(func.count()).select_from(Project).where(Project.owner_id == api.owner)
    )
    listed = await api.listed()

    assert (status, stored) == (201, 1)
    assert listed.status_code == 200
    assert listed.json()["total"] == 1


@pytest.mark.asyncio
async def test_an_incomplete_normalization_report_does_not_fail_the_list(api: Api) -> None:
    api.db.add(Project(name="Old", owner_id=api.owner, is_public=True, normalization_report="{}"))
    await api.db.commit()

    listed = await api.client.get("/projects", params={"search": "Old"})

    assert listed.status_code == 200
