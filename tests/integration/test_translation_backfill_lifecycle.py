"""Translation backfill job rows against a real PostgreSQL."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.api.routes import translation as routes
from ontokit.core.auth import CurrentUser
from ontokit.core.config import settings
from ontokit.models.project import Project
from ontokit.models.translation import TranslationJob
from ontokit.schemas.translation import TranslationBackfillRequest
from ontokit.services.translation_backfill import BackfillLiteral
from ontokit.services.translation_jobs import (
    MAX_CONSECUTIVE_BACKFILL_FAILURES,
    TranslationBackfillStopped,
    run_translation_backfill_job,
)

LITERALS = [
    BackfillLiteral(f"https://example.test/{index}", "https://example.test/p", "Cat", "en", "fr")
    for index in range(3)
]


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncGenerator[UUID, None]:
    pid = uuid4()
    real_db_session.add(Project(id=pid, name="Backfill", owner_id="owner"))
    await real_db_session.commit()
    yield pid
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == pid))
    await real_db_session.commit()


async def _add_job(db: AsyncSession, project_id: UUID, **values: Any) -> UUID:
    job_id = uuid4()
    db.add(TranslationJob(id=job_id, project_id=project_id, branch="main", **values))
    await db.commit()
    return job_id


async def _row(db: AsyncSession, job_id: UUID) -> tuple[str, int, str | None]:
    """Read committed columns, not the session's own copy of the object."""
    await db.rollback()
    row = (
        await db.execute(
            select(
                TranslationJob.status,
                TranslationJob.completed_literals,
                TranslationJob.error_message,
            ).where(TranslationJob.id == job_id)
        )
    ).one()
    return row.status, row.completed_literals, row.error_message


async def _run(
    db: AsyncSession,
    project_id: UUID,
    job_id: UUID,
    runner: Any,
    literals: list[BackfillLiteral] = LITERALS,
) -> dict[str, Any]:
    with patch(
        "ontokit.services.translation_jobs.select_backfill_literals",
        AsyncMock(return_value=literals),
    ):
        return await run_translation_backfill_job(
            {"db": db}, str(project_id), "main", str(job_id), "actor", task_runner=runner
        )


async def _launch(db: AsyncSession, project_id: UUID) -> str:
    pool = AsyncMock()
    pool.enqueue_job.return_value = Mock()
    with (
        patch.object(routes, "_require_owner_or_admin", AsyncMock()),
        patch.object(routes, "get_arq_pool", AsyncMock(return_value=pool)),
    ):
        accepted = await routes.launch_translation_backfill(
            project_id, TranslationBackfillRequest(branch="main"), db, CurrentUser(id="owner")
        )
    return accepted.job_id


@pytest.mark.asyncio
async def test_timeout_mid_query_fails_the_row_and_frees_the_project(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    job_id = await _add_job(real_db_session, project_id, status="pending")
    calls = 0

    async def runner(ctx: dict[str, Any], *_args: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            await ctx["db"].execute(text("SELECT pg_sleep(30)"))

    # ARQ runs a job exactly this way: wait_for around the coroutine.
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(_run(real_db_session, project_id, job_id, runner), 0.5)

    status, completed, error = await _row(real_db_session, job_id)
    assert (status, completed) == ("failed", 1)
    assert error is not None and "TRANSLATION_BACKFILL_TIMEOUT_SECONDS" in error
    assert await _launch(real_db_session, project_id)


@pytest.mark.asyncio
async def test_database_error_fails_the_row(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    job_id = await _add_job(real_db_session, project_id, status="pending")

    async def runner(ctx: dict[str, Any], *_args: Any) -> None:
        await ctx["db"].execute(text("SELECT 1 / 0"))

    with pytest.raises(DBAPIError):
        await _run(real_db_session, project_id, job_id, runner)

    status, completed, error = await _row(real_db_session, job_id)
    assert (status, completed) == ("failed", 0)
    assert error is not None and "division by zero" in error


@pytest.mark.asyncio
async def test_row_of_a_dead_worker_reads_as_failed_and_does_not_block_a_launch(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    long_ago = datetime.now(UTC) - timedelta(
        seconds=settings.translation_backfill_timeout_seconds, hours=1
    )
    dead = await _add_job(real_db_session, project_id, status="running", started_at=long_ago)

    with patch.object(routes, "_require_member", AsyncMock(return_value="viewer")):
        status = await routes.get_translation_backfill_status(
            project_id, "main", real_db_session, CurrentUser(id="owner")
        )
    assert status is not None and status.status == "failed"

    launched = await _launch(real_db_session, project_id)
    assert launched != str(dead)
    assert (await _row(real_db_session, dead))[0] == "failed"


@pytest.mark.asyncio
async def test_live_job_still_refuses_a_second_launch(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    job_id = await _add_job(
        real_db_session, project_id, status="running", started_at=datetime.now(UTC)
    )

    with pytest.raises(HTTPException) as refused:
        await _launch(real_db_session, project_id)

    assert refused.value.status_code == 409
    assert (await _row(real_db_session, job_id))[0] == "running"


@pytest.mark.asyncio
async def test_rerun_yields_to_a_newer_job(real_db_session: AsyncSession, project_id: UUID) -> None:
    """A shutdown fails the row, the user relaunches, then ARQ reruns the first job."""
    first = await _add_job(
        real_db_session, project_id, status="failed", started_at=datetime.now(UTC)
    )
    second = await _add_job(real_db_session, project_id, status="pending")
    runner = AsyncMock()

    result = await _run(real_db_session, project_id, first, runner)

    assert result["status"] == "skipped"
    runner.assert_not_awaited()
    assert (await _row(real_db_session, first))[0] == "failed"
    assert (await _row(real_db_session, second))[0] == "pending"


@pytest.mark.asyncio
async def test_relaunches_get_past_texts_that_can_never_be_translated(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    """Texts that keep failing stay at the front of the queue at every relaunch."""
    hopeless = [
        BackfillLiteral(
            f"https://example.test/bad{index}", "https://example.test/p", "-", "en", "fr"
        )
        for index in range(MAX_CONSECUTIVE_BACKFILL_FAILURES)
    ]
    translated: list[str] = []

    async def runner(
        _ctx: Any, _project: str, _branch: str, _actor: str, literal: BackfillLiteral
    ) -> str | None:
        if literal in hopeless:
            return "invalid_response"
        translated.append(literal.entity_iri)
        return None

    for _launch_number in range(2):
        job_id = await _add_job(real_db_session, project_id, status="pending")
        remaining = [item for item in LITERALS if item.entity_iri not in translated]
        with pytest.raises(TranslationBackfillStopped):
            await _run(real_db_session, project_id, job_id, runner, [*hopeless, *remaining])

        status, completed, error = await _row(real_db_session, job_id)
        assert (status, completed) == ("failed", len(remaining))
        assert error is not None and "invalid_response: 5" in error

    assert translated == [item.entity_iri for item in LITERALS]
