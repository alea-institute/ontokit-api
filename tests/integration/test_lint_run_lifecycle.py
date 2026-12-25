"""Lint run rows against a real PostgreSQL: every run ends, and a dead one frees the project."""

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

from ontokit.api.routes import lint as routes
from ontokit.core.auth import CurrentUser
from ontokit.models.lint import LintRun
from ontokit.models.project import Project, ProjectMember
from ontokit.services.linter import LintResult
from ontokit.worker import run_lint_task

USER = CurrentUser(id="owner")


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncGenerator[UUID, None]:
    pid = uuid4()
    real_db_session.add(Project(id=pid, name="Lint", owner_id="owner", source_file_path="o.ttl"))
    await real_db_session.flush()
    real_db_session.add(ProjectMember(project_id=pid, user_id="owner", role="owner"))
    await real_db_session.commit()
    yield pid
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == pid))
    await real_db_session.commit()


async def _lint(db: AsyncSession, project_id: UUID, lint: Any) -> AsyncMock:
    redis = AsyncMock()
    ontology = Mock(load_from_storage=AsyncMock())
    git = Mock()
    git.return_value.repository_exists.return_value = False
    with (
        patch("ontokit.worker.get_storage_service"),
        patch("ontokit.worker.get_ontology_service", return_value=ontology),
        patch("ontokit.worker.BareGitRepositoryService", git),
        patch("ontokit.worker.get_linter", return_value=Mock(lint=lint)),
    ):
        await run_lint_task({"db": db, "redis": redis}, str(project_id))
    return redis


async def _runs(db: AsyncSession, project_id: UUID) -> list[tuple[str, str | None]]:
    """Read committed columns, not the session's own copy of the rows."""
    await db.rollback()
    rows = await db.execute(
        select(LintRun.status, LintRun.error_message).where(LintRun.project_id == project_id)
    )
    return [(row.status, row.error_message) for row in rows]


async def _trigger(db: AsyncSession, project_id: UUID) -> str:
    pool = AsyncMock()
    pool.enqueue_job.return_value = Mock(job_id="lint-1")
    with patch.object(routes, "get_arq_pool", AsyncMock(return_value=pool)):
        return (await routes.trigger_lint(project_id, db, USER)).status


@pytest.mark.asyncio
async def test_timeout_fails_the_run_and_the_next_lint_can_start(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    async def slow(*_args: Any) -> list[LintResult]:
        await real_db_session.execute(text("SELECT pg_sleep(30)"))
        return []

    # ARQ runs a job exactly this way: wait_for around the coroutine.
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(_lint(real_db_session, project_id, slow), 0.5)

    [(status, error)] = await _runs(real_db_session, project_id)
    assert status == "failed"
    assert error is not None and "longer than 300 seconds" in error
    assert await _trigger(real_db_session, project_id) == "queued"


@pytest.mark.asyncio
async def test_issue_the_database_rejects_fails_the_run(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    issue = LintResult(
        issue_type="warning",
        rule_id="missing-label",
        message="Resource has no rdfs:label annotation",
        subject_iri="https://example.test/" + "x" * 2000,
        subject_type="class",
    )

    with pytest.raises(DBAPIError):
        await _lint(real_db_session, project_id, AsyncMock(return_value=[issue]))

    [(status, error)] = await _runs(real_db_session, project_id)
    assert status == "failed"
    assert error is not None and "value too long" in error


@pytest.mark.asyncio
async def test_run_of_a_dead_worker_reads_as_failed_and_does_not_block(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    real_db_session.add(
        LintRun(
            project_id=project_id,
            status="running",
            started_at=datetime.now(UTC) - timedelta(hours=1),
        )
    )
    await real_db_session.commit()

    summary = await routes.get_lint_status(project_id, real_db_session, USER)
    assert summary.last_run is not None and summary.last_run.status == "failed"
    assert await _trigger(real_db_session, project_id) == "queued"


@pytest.mark.asyncio
async def test_two_live_runs_answer_conflict_not_a_server_error(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    real_db_session.add_all([LintRun(project_id=project_id, status="running") for _ in range(2)])
    await real_db_session.commit()

    with pytest.raises(HTTPException) as refused:
        await _trigger(real_db_session, project_id)

    assert refused.value.status_code == 409
