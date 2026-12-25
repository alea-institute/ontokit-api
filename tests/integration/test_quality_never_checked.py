"""Real Redis proof that a check that never ran does not look like a clean one."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from redis.asyncio import Redis

from ontokit.api.routes import quality
from ontokit.core.auth import get_current_user_optional
from ontokit.core.database import get_db
from ontokit.main import app as product
from ontokit.schemas.quality import ConsistencyCheckResult, DuplicateDetectionResult

WHEN = "2026-01-02T03:04:05+00:00"


@pytest_asyncio.fixture
async def client(real_redis: Redis) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(quality.router, prefix="/projects")
    app.dependency_overrides[get_db] = lambda: AsyncMock()
    app.dependency_overrides[get_current_user_optional] = lambda: None
    with (
        patch.object(quality, "_get_redis", lambda: real_redis),
        patch.object(quality, "verify_project_access", AsyncMock()),
        patch.object(quality, "resolve_branch", AsyncMock(return_value="main")),
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as result:
            yield result


def _clean_check(project_id: UUID) -> str:
    return ConsistencyCheckResult(
        project_id=str(project_id), branch="main", issues=[], checked_at=WHEN, duration_ms=1
    ).model_dump_json()


def _clean_detection(_project_id: UUID) -> str:
    return DuplicateDetectionResult(clusters=[], threshold=0.85, checked_at=WHEN).model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "key", "findings", "clean"),
    [
        ("issues", "quality", "issues", _clean_check),
        ("duplicates/latest", "duplicates", "clusters", _clean_detection),
    ],
)
async def test_only_a_finished_run_has_a_time(
    client: httpx.AsyncClient,
    real_redis: Redis,
    path: str,
    key: str,
    findings: str,
    clean: Callable[[UUID], str],
) -> None:
    project_id = uuid4()
    url = f"/projects/{project_id}/quality/{path}"

    never = (await client.get(url)).json()
    assert (never[findings], never["checked_at"]) == ([], None)

    await real_redis.set(f"{key}:{project_id}:main", clean(project_id), ex=60)
    finished = (await client.get(url)).json()
    assert (finished[findings], finished["checked_at"]) == ([], WHEN)


@pytest.mark.parametrize("schema", ["ConsistencyCheckResult", "DuplicateDetectionResult"])
def test_document_says_the_time_can_be_null(schema: str) -> None:
    definition = product.openapi()["components"]["schemas"][schema]
    assert {"type": "null"} in definition["properties"]["checked_at"]["anyOf"]
    assert "checked_at" in definition["required"]
