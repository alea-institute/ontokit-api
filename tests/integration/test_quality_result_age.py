"""Proofs that a stored check says whether its branch has moved: real PostgreSQL, git, and Redis."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from rdflib import Graph
from redis.asyncio import Redis
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit import worker
from ontokit.api.routes import quality
from ontokit.core.auth import get_current_user_optional
from ontokit.core.config import settings
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project
from ontokit.services.ontology_index import OntologyIndexService

BEFORE = """@prefix : <http://example.test/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
:A a owl:Class ; rdfs:label "Lease agreement" .
:B a owl:Class ; rdfs:label "Lease agreement" .
"""
AFTER = BEFORE + ':C a owl:Class ; rdfs:label "Deed" .\n'


class Case:
    def __init__(
        self, db: AsyncSession, redis: Redis, root: Path, client: httpx.AsyncClient
    ) -> None:
        self.db, self.redis, self.client = db, redis, client
        self.project_id, self.git = uuid4(), BareGitRepositoryService(str(root))
        self.git.initialize_repository(self.project_id, BEFORE.encode(), "ontology.ttl")

    def commit(self, content: str) -> str:
        return self.git.commit_changes(
            self.project_id, content.encode(), "ontology.ttl", "Edit", branch_name="main"
        ).hash

    def head(self) -> str:
        return self.git.get_repository(self.project_id).get_branch_commit_hash("main")

    async def index(self, content: str) -> None:
        graph = Graph().parse(data=content, format="turtle")
        await OntologyIndexService(self.db).full_reindex(
            self.project_id, "main", graph, self.head()
        )
        await self.db.commit()

    async def check(self, path: str) -> None:
        """Run the job behind ``path`` as the worker does."""
        # The job publishes and stores through one connection.
        ctx = {"db": self.db, "redis": self.redis}
        if path == "issues":
            await worker.run_consistency_check_task(ctx, str(self.project_id), "main")
        else:
            await worker.run_duplicate_detection_task(ctx, str(self.project_id), "main")

    async def read(self, path: str) -> dict[str, Any]:
        response = await self.client.get(f"/projects/{self.project_id}/quality/{path}")
        assert response.status_code == 200, response.text
        return response.json()  # type: ignore[no-any-return]


@pytest_asyncio.fixture
async def case(
    real_db_session: AsyncSession,
    real_redis: Redis,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Case]:
    db = real_db_session
    monkeypatch.setattr(settings, "git_repos_base_path", str(tmp_path))
    app = FastAPI()
    app.include_router(quality.router, prefix="/projects")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user_optional] = lambda: None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        result = Case(db, real_redis, tmp_path, client)
        db.add(
            Project(
                id=result.project_id,
                name="Age",
                owner_id="owner",
                is_public=True,
                source_file_path=f"projects/{result.project_id}/ontology.ttl",
            )
        )
        await db.commit()
        await result.index(BEFORE)
        with (
            patch.object(quality, "_get_redis", lambda: real_redis),
            patch("ontokit.git.bare_repository.get_bare_git_service", return_value=result.git),
        ):
            yield result
    await db.rollback()
    await OntologyIndexService(db).delete_project_index(result.project_id)
    await db.execute(delete(Project).where(Project.id == result.project_id))
    await db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["issues", "duplicates/latest"])
async def test_result_says_when_its_branch_has_moved(case: Case, path: str) -> None:
    never = await case.read(path)
    assert (never["commit_hash"], never["is_current"]) == (None, None)

    checked = case.head()
    await case.check(path)
    fresh = await case.read(path)
    assert (fresh["commit_hash"], fresh["is_current"]) == (checked, True)

    case.commit(AFTER)
    outdated = await case.read(path)
    assert (outdated["commit_hash"], outdated["is_current"]) == (checked, False)
    assert outdated["checked_at"] == fresh["checked_at"]


@pytest.mark.asyncio
async def test_duplicates_found_in_an_old_index_are_not_current(case: Case) -> None:
    """Detection reads the index, which can lag behind the branch."""
    indexed = case.head()
    case.commit(AFTER)

    await case.check("duplicates/latest")

    result = await case.read("duplicates/latest")
    assert (result["commit_hash"], result["is_current"]) == (indexed, False)
