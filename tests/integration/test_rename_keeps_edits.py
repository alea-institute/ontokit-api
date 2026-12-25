"""HTTP proof, with real PostgreSQL and git, that a rename never brings back the import."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import Depends, FastAPI
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.api.routes import projects
from ontokit.core.auth import CurrentUser, get_current_user
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.services.project_service import ProjectService
from ontokit.services.storage import StorageService

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
IMPORTED = b"""@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix dc: <http://purl.org/dc/elements/1.1/> .
<http://example.test/o> a owl:Ontology ; dc:title "Before" .
"""
EDITED = IMPORTED + b"<http://example.test/o#Added> a owl:Class .\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("repository_path", ["ontology.ttl", "src/legal.ttl"])
async def test_rename_keeps_every_edit(
    real_db_session: AsyncSession, tmp_path: Path, repository_path: str
) -> None:
    """The second path is a project that lost its GitHub connection, and with it the path."""
    project_id = uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, EDITED, repository_path)
    real_db_session.add(
        Project(
            id=project_id,
            name="Before",
            owner_id="owner",
            source_file_path=f"bucket/projects/{project_id}/ontology.ttl",
        )
    )
    await real_db_session.flush()
    real_db_session.add(ProjectMember(project_id=project_id, user_id="owner", role="owner"))
    await real_db_session.commit()
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)
    storage = AsyncMock(spec=StorageService)
    storage.download_file.return_value = IMPORTED

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    def service(db: Annotated[AsyncSession, Depends(get_db)]) -> ProjectService:
        return ProjectService(db, git)

    app = FastAPI()
    app.include_router(projects.router, prefix="/projects")
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[projects.get_git] = lambda: git
    app.dependency_overrides[projects.get_service] = service
    app.dependency_overrides[projects.get_storage] = lambda: storage
    app.dependency_overrides[get_current_user] = lambda: OWNER
    try:
        with patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.patch(f"/projects/{project_id}", json={"name": "After"})
    finally:
        await real_db_session.execute(delete(Project).where(Project.id == project_id))
        await real_db_session.commit()

    assert response.status_code == 200, response.text
    assert response.json()["name"] == "After"
    files = git.get_repository(project_id).list_files("main")
    assert files == [repository_path]
    assert "#Added" in git.get_file_at_version(project_id, repository_path, "main")
