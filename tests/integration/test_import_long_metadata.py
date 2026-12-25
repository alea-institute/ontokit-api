"""HTTP proofs, with real PostgreSQL and git, that long metadata cannot fail an import."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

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
<{iri}> a owl:Ontology{label} .
"""


class Api:
    def __init__(
        self, client: httpx.AsyncClient, db: AsyncSession, owner: str, git: BareGitRepositoryService
    ) -> None:
        self.client = client
        self.db = db
        self.owner = owner
        self.git = git

    async def import_(
        self,
        *,
        iri: str = "http://example.test/o",
        title: str | None = "Example",
        filename: str = "o.ttl",
        **form: str,
    ) -> httpx.Response:
        label = f' ; rdfs:label "{title}"' if title else ""
        return await self.client.post(
            "/projects/import",
            files={"file": (filename, TURTLE.format(iri=iri, label=label).encode())},
            data={"is_public": "false", **form},
        )

    async def count(self) -> int | None:
        return await self.db.scalar(
            select(func.count()).select_from(Project).where(Project.owner_id == self.owner)
        )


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
        yield Api(client, real_db_session, owner, git)
    await client.aclose()
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.owner_id == owner))
    await real_db_session.commit()


@pytest.mark.asyncio
async def test_long_title_is_shortened_and_the_ontology_keeps_it(api: Api) -> None:
    response = await api.import_(title="Long title " * 40)

    assert response.status_code == 201
    name = response.json()["name"]
    assert len(name) <= 255 and name.startswith("Long title Long") and name.endswith("...")
    content = api.git.get_file_from_branch(UUID(response.json()["id"]), "main", "ontology.ttl")
    assert b"Long title " * 40 in content


@pytest.mark.asyncio
async def test_long_file_name_is_shortened(api: Api) -> None:
    response = await api.import_(title=None, filename="f" * 300 + ".ttl")

    assert response.status_code == 201
    assert response.json()["name"] == "f" * 252 + "..."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_",
    [
        {"iri": "http://example.test/" + "o" * 1000},
        {"name": "n" * 256},
        {"description": "d" * 5001},
    ],
    ids=["iri", "name", "description"],
)
async def test_values_that_cannot_be_shortened_are_refused(
    api: Api, request_: dict[str, str]
) -> None:
    response = await api.import_(**request_)

    assert response.status_code == 422
    assert await api.count() == 0
