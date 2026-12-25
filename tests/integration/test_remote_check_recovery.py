"""PostgreSQL proofs that a failed remote check never blocks the next one."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.core.auth import CurrentUser
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import GitHubIntegration
from ontokit.models.remote_sync import RemoteSyncConfig, SyncEvent
from ontokit.services.remote_sync_service import RemoteSyncService
from ontokit.worker import run_remote_check_task

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
POOL = "ontokit.services.remote_sync_service.get_arq_pool"


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    project = Project(id=result, name="Remote check", owner_id=OWNER.id)
    project.members.append(ProjectMember(user_id=OWNER.id, role="owner"))
    real_db_session.add(project)
    await real_db_session.flush()
    real_db_session.add_all(
        [
            GitHubIntegration(project_id=result, repo_owner="org", repo_name="repo"),
            RemoteSyncConfig(
                project_id=result, repo_owner="org", repo_name="repo", file_path="ontology.ttl"
            ),
        ]
    )
    await real_db_session.commit()
    try:
        yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == result))
        await real_db_session.commit()


async def _config(db: AsyncSession, project_id: UUID) -> RemoteSyncConfig:
    await db.rollback()
    row = await db.scalar(
        select(RemoteSyncConfig)
        .where(RemoteSyncConfig.project_id == project_id)
        .execution_options(populate_existing=True)
    )
    assert row is not None
    return row


def _queue() -> AsyncMock:
    return AsyncMock(
        return_value=SimpleNamespace(
            enqueue_job=AsyncMock(return_value=SimpleNamespace(job_id="job"))
        )
    )


@pytest.mark.asyncio
async def test_queue_outage_leaves_the_next_check_available(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    service = RemoteSyncService(real_db_session)
    with (
        patch(POOL, AsyncMock(side_effect=ConnectionError("queue down"))),
        pytest.raises(HTTPException) as refused,
    ):
        await service.trigger_check(project_id, OWNER)
    assert refused.value.status_code == 500
    assert "queue down" not in str(refused.value.detail)

    config = await _config(real_db_session, project_id)
    assert (config.status, config.error_message) == ("error", "Failed to enqueue check job")
    with patch(POOL, _queue()):
        assert (await service.trigger_check(project_id, OWNER)).job_id == "job"


@pytest.mark.asyncio
async def test_concurrent_triggers_queue_one_check(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)
    ready = asyncio.Barrier(2)

    async def trigger() -> object:
        async with sessions() as db:
            service = RemoteSyncService(db)
            verify = service._verify_access

            async def verify_together(*args: object, **kwargs: object) -> str | None:
                role = await verify(*args, **kwargs)  # type: ignore[arg-type]
                await ready.wait()
                return role

            service._verify_access = verify_together  # type: ignore[method-assign]
            return await service.trigger_check(project_id, OWNER)

    with patch(POOL, _queue()):
        results = await asyncio.gather(trigger(), trigger(), return_exceptions=True)

    refusals = [result for result in results if isinstance(result, HTTPException)]
    assert [refusal.status_code for refusal in refusals] == [409]


@pytest.mark.asyncio
@pytest.mark.parametrize(("age", "accepted"), [(5, False), (60, True)])
async def test_abandoned_check_expires(
    real_db_session: AsyncSession, project_id: UUID, age: int, accepted: bool
) -> None:
    """A worker that dies or times out mid-check cannot report back."""
    await real_db_session.execute(
        update(RemoteSyncConfig)
        .where(RemoteSyncConfig.project_id == project_id)
        .values(status="checking", updated_at=datetime.now(UTC) - timedelta(minutes=age))
    )
    await real_db_session.commit()
    real_db_session.expire_all()
    service = RemoteSyncService(real_db_session)

    with patch(POOL, _queue()):
        if accepted:
            assert (await service.trigger_check(project_id, OWNER)).job_id == "job"
            # The new check owns a fresh window even though the status did not change.
            with pytest.raises(HTTPException) as refused:
                await service.trigger_check(project_id, OWNER)
        else:
            with pytest.raises(HTTPException) as refused:
                await service.trigger_check(project_id, OWNER)
    assert refused.value.status_code == 409


@pytest.mark.asyncio
async def test_database_failure_in_the_worker_is_recorded(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    await real_db_session.execute(
        update(RemoteSyncConfig)
        .where(RemoteSyncConfig.project_id == project_id)
        .values(status="checking")
    )
    await real_db_session.commit()
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)

    async with sessions() as db:

        async def fail_in_the_database(*_args: object, **_kwargs: object) -> str:
            await db.execute(text("SELECT 1 / 0"))
            raise AssertionError("unreachable")

        with (
            patch(
                "ontokit.services.mirror_credential.resolve_mirror_credential",
                fail_in_the_database,
            ),
            pytest.raises(Exception, match="division by zero"),
        ):
            await run_remote_check_task(
                {"db": db, "redis": MagicMock(publish=AsyncMock())}, str(project_id)
            )

    config = await _config(real_db_session, project_id)
    assert config.status == "error"
    events = await real_db_session.scalars(
        select(SyncEvent.event_type).where(SyncEvent.project_id == project_id)
    )
    assert list(events) == ["error"]
