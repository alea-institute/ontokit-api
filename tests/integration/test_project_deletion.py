"""HTTP proofs, with real PostgreSQL and git, that deleting a project removes all of it, once."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.api.routes import projects
from ontokit.core.auth import CurrentUser, get_current_user, get_current_user_optional
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.normalization import NormalizationRun
from ontokit.models.project import Project, ProjectMember
from ontokit.services.project_service import ProjectService
from ontokit.services.storage import StorageService


class Api:
    def __init__(
        self, client: httpx.AsyncClient, db: AsyncSession, owner: str, objects: set[str]
    ) -> None:
        self.client = client
        self.db = db
        self.owner = owner
        self.objects = objects

    async def add(self, **values: object) -> UUID:
        project = Project(**{"id": uuid4(), "name": "Delete me", "owner_id": self.owner, **values})
        project.members.extend(
            ProjectMember(user_id=user, role=role)
            for user, role in ((self.owner, "owner"), ("editor", "editor"))
        )
        self.db.add(project)
        await self.db.flush()
        self.db.add(
            NormalizationRun(
                project_id=project.id,
                triggered_by=self.owner,
                trigger_type="import",
                report_json="{}",
                original_format="Turtle",
                original_size_bytes=1,
                normalized_size_bytes=1,
                triple_count=1,
            )
        )
        await self.db.commit()
        return project.id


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

    objects: set[str] = set()
    storage = StorageService()
    storage.client = MagicMock()
    storage.client.list_objects.side_effect = lambda _bucket, prefix, recursive: [  # noqa: ARG005
        SimpleNamespace(object_name=key) for key in sorted(objects) if key.startswith(prefix)
    ]
    storage.client.remove_object.side_effect = lambda bucket_name, object_name: objects.discard(  # noqa: ARG005
        object_name
    )
    user = CurrentUser(id=owner, name="Owner", email="owner@example.test")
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
    with patch.object(projects, "notify_sitemap_remove", AsyncMock()):
        yield Api(client, real_db_session, owner, objects)
    await client.aclose()
    await real_db_session.rollback()
    for demo in (True, False):
        await real_db_session.execute(
            delete(Project).where(Project.owner_id == owner, Project.is_demo.is_(demo))
        )
    await real_db_session.commit()


@pytest.mark.asyncio
async def test_deletion_removes_the_stored_ontology(api: Api) -> None:
    bucket = StorageService().bucket
    project_id, other_id = uuid4(), uuid4()
    await api.add(id=project_id, source_file_path=f"{bucket}/projects/{project_id}/ontology.ttl")
    kept = f"projects/{other_id}/ontology.ttl"
    api.objects.update(
        {
            f"projects/{project_id}/ontology.ttl",
            f"{bucket}/projects/{project_id}/ontology.ttl",
            kept,
        }
    )

    response = await api.client.delete(f"/projects/{project_id}")

    assert response.status_code == 204
    assert api.objects == {kept}


@pytest.mark.asyncio
async def test_project_with_demos_answers_conflict_and_stays(api: Api) -> None:
    source_id = await api.add()
    await api.add(is_demo=True, demo_source_project_id=source_id)

    response = await api.client.delete(f"/projects/{source_id}")

    assert response.status_code == 409
    assert "demo" in response.json()["detail"].lower()
    assert await api.db.scalar(select(Project.id).where(Project.id == source_id)) == source_id


@pytest.mark.asyncio
async def test_simultaneous_deletions_succeed_once(api: Api) -> None:
    for _ in range(5):
        project_id = await api.add()
        responses = await asyncio.gather(
            *(api.client.delete(f"/projects/{project_id}") for _ in range(4))
        )
        assert sorted(r.status_code for r in responses) == [204, 404, 404, 404]
