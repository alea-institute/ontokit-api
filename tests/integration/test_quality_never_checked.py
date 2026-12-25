"""Real Redis proof that a check that never ran does not look like a clean one."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from redis.asyncio import Redis

from ontokit import worker
from ontokit.api.routes import quality
from ontokit.core.auth import CurrentUser, get_current_user, get_current_user_optional
from ontokit.core.database import get_db
from ontokit.main import app as product
from ontokit.schemas.quality import ConsistencyCheckResult, DuplicateDetectionResult
from ontokit.services import duplicate_detection_service
from ontokit.services.ontology_index import OntologyIndexService

WHEN = "2026-01-02T03:04:05+00:00"


@pytest_asyncio.fixture
async def client(real_redis: Redis) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(quality.router, prefix="/projects")
    app.dependency_overrides[get_db] = lambda: AsyncMock()
    app.dependency_overrides[get_current_user_optional] = lambda: None
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(id="u", name="U")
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("trigger", "path", "job"),
    [
        ("check", "issues", worker.run_consistency_check_task),
        ("duplicates", "duplicates/latest", worker.run_duplicate_detection_task),
    ],
)
async def test_each_state_of_the_latest_run_reads_differently(
    client: httpx.AsyncClient,
    real_redis: Redis,
    path: str,
    trigger: str,
    job: Callable[..., Awaitable[object]],
) -> None:
    """The real job writes each state; only its inputs are stand-ins."""
    project_id = uuid4()
    queue = AsyncMock()

    async def answer() -> tuple[str, bool]:
        body = (await client.get(f"/projects/{project_id}/quality/{path}")).json()
        assert body.get("issues", body.get("clusters")) == []
        return body["last_run"], body["checked_at"] is not None

    async def start() -> dict[str, object]:
        with patch.object(quality, "get_arq_pool", AsyncMock(return_value=queue)):
            started = await client.post(f"/projects/{project_id}/quality/{trigger}")
        assert started.status_code == 200, started.text
        arguments = list(queue.enqueue_job.await_args.args[1:])
        names = ["project_id", "branch", "threshold", "job_id"]
        return dict(
            zip(names if len(arguments) == 4 else [*names[:2], "job_id"], arguments, strict=True)
        )

    def context(project: object) -> dict[str, object]:
        db = AsyncMock()
        db.execute.return_value = Mock(scalar_one_or_none=Mock(return_value=project))
        return {"db": db, "redis": real_redis}

    assert await answer() == ("none", False)

    failing = await start()
    assert await answer() == ("running", False)
    missing = patch.object(OntologyIndexService, "get_index_status", AsyncMock(return_value=None))
    indexing = patch.object(real_redis, "enqueue_job", AsyncMock(), create=True)
    with missing, indexing, pytest.raises(ValueError):
        await job(context(None), **failing)
    assert await answer() == ("failed", False)

    passing = await start()
    git, commit = Mock(), "0" * 40
    git.return_value.get_file_from_branch.return_value = b""
    git.return_value.get_repository.return_value.get_branch_commit_hash.return_value = commit
    index = AsyncMock(return_value=Mock(indexed_at=WHEN, commit_hash=commit))
    clean = DuplicateDetectionResult(clusters=[], threshold=0.85, checked_at=WHEN)
    with (
        patch.object(worker, "BareGitRepositoryService", git),
        patch.object(worker, "get_git_ontology_path", lambda _project: "ontology.ttl"),
        patch.object(OntologyIndexService, "get_index_status", index),
        patch.object(
            duplicate_detection_service, "find_duplicates_sql", AsyncMock(return_value=clean)
        ),
    ):
        await job(context(Mock()), **passing)
    assert await answer() == ("finished", True)

    # A new run keeps the earlier findings readable until it ends.
    await start()
    assert await answer() == ("running", True)


@pytest.mark.parametrize("schema", ["ConsistencyCheckResult", "DuplicateDetectionResult"])
def test_document_says_the_time_can_be_null(schema: str) -> None:
    definition = product.openapi()["components"]["schemas"][schema]
    assert {"type": "null"} in definition["properties"]["checked_at"]["anyOf"]
    assert "checked_at" in definition["required"]
