"""Concurrent and interrupted index runs, on real PostgreSQL and a real Git repository."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from arq import Retry
from rdflib import Graph
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.config import settings
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.ontology_index import IndexedEntity, OntologyIndexStatus
from ontokit.models.project import Project
from ontokit.services.ontology import OntologyService
from ontokit.worker import run_ontology_index_task

PREFIX = """@prefix : <http://example.org/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
"""
OLD = PREFIX + ":Contract a owl:Class .\n"
NEW = OLD + ":Lease a owl:Class .\n"
Load = Callable[[], Awaitable[Graph]]


@pytest_asyncio.fixture
async def project_id(
    real_db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[UUID, None]:
    monkeypatch.setattr(settings, "git_repos_base_path", str(tmp_path))
    pid = uuid4()
    real_db_session.add(Project(id=pid, name="Index", owner_id="owner", source_file_path="o.ttl"))
    await real_db_session.commit()
    BareGitRepositoryService().initialize_repository(pid, OLD.encode(), "o.ttl")
    yield pid
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == pid))
    await real_db_session.commit()


def _commit_new(project_id: UUID) -> str:
    return (
        BareGitRepositoryService()
        .commit_changes(
            project_id, NEW.encode(), "o.ttl", "Add Lease", "Owner", "owner@example.test", "main"
        )
        .hash
    )


async def _run(
    session: AsyncSession,
    project_id: UUID,
    commit_hash: str | None = None,
    *,
    around_load: Callable[[Load], Awaitable[Graph]] | None = None,
    job_try: int = 1,
) -> AsyncMock:
    """One try of the job, in its own session as in the worker, beside the test's."""
    service, redis = OntologyService(), AsyncMock()
    real_load = service.load_from_git

    async def load(*args: Any) -> Graph:
        if around_load is None:
            return await real_load(*args)
        return await around_load(lambda: real_load(*args))

    async with AsyncSession(session.bind, expire_on_commit=False) as db:
        with (
            patch("ontokit.worker.get_storage_service"),
            patch("ontokit.worker.get_ontology_service", return_value=service),
            patch.object(service, "load_from_git", load),
        ):
            await run_ontology_index_task(
                {"db": db, "redis": redis, "job_try": job_try}, str(project_id), "main", commit_hash
            )
    return redis


async def _index(db: AsyncSession, project_id: UUID) -> tuple[str, str | None, set[str]]:
    await db.rollback()
    row = (
        await db.execute(
            select(OntologyIndexStatus.status, OntologyIndexStatus.commit_hash).where(
                OntologyIndexStatus.project_id == project_id
            )
        )
    ).one()
    names = await db.scalars(
        select(IndexedEntity.local_name).where(IndexedEntity.project_id == project_id)
    )
    return row.status, row.commit_hash, set(names)


@pytest.mark.asyncio
async def test_commit_during_another_run_is_indexed_once_that_run_ends(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    old_head = BareGitRepositoryService().get_repository(project_id).get_branch_commit_hash("main")
    # Another worker holds the index for the old commit.
    real_db_session.add(
        OntologyIndexStatus(
            project_id=project_id,
            branch="main",
            status="indexing",
            updated_at=datetime.now(UTC),
            commit_hash=old_head,
        )
    )
    await real_db_session.commit()
    new_head = _commit_new(project_id)

    with pytest.raises(Retry):
        await _run(real_db_session, project_id, new_head)

    # The other run ends, and ARQ reruns the job that had to wait.
    status = await real_db_session.scalar(
        select(OntologyIndexStatus).where(OntologyIndexStatus.project_id == project_id)
    )
    assert status is not None
    status.status = "ready"
    await real_db_session.commit()
    await _run(real_db_session, project_id, new_head, job_try=2)

    assert await _index(real_db_session, project_id) == ("ready", new_head, {"Contract", "Lease"})


@pytest.mark.asyncio
async def test_giving_up_on_a_held_index_reports_failure(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    real_db_session.add(
        OntologyIndexStatus(
            project_id=project_id, branch="main", status="indexing", updated_at=datetime.now(UTC)
        )
    )
    await real_db_session.commit()

    with pytest.raises(RuntimeError, match="already being indexed"):
        await _run(real_db_session, project_id, job_try=10)


@pytest.mark.asyncio
async def test_slow_run_of_an_old_commit_does_not_replace_the_newer_index(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    old_head = BareGitRepositoryService().get_repository(project_id).get_branch_commit_hash("main")
    new_head = ""

    async def newer_commit_lands_meanwhile(load: Load) -> Graph:
        nonlocal new_head
        graph = await load()
        new_head = _commit_new(project_id)
        await _run(real_db_session, project_id, new_head)
        assert (await _index(real_db_session, project_id))[1] == new_head
        return graph

    with pytest.raises(Retry):
        await _run(real_db_session, project_id, old_head, around_load=newer_commit_lands_meanwhile)
    await _run(real_db_session, project_id, old_head, job_try=2)

    assert await _index(real_db_session, project_id) == ("ready", new_head, {"Contract", "Lease"})


@pytest.mark.asyncio
async def test_index_records_the_commit_it_loaded(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    old_head = BareGitRepositoryService().get_repository(project_id).get_branch_commit_hash("main")
    new_head = _commit_new(project_id)

    await _run(
        real_db_session, project_id, old_head
    )  # queued for the old commit, runs after the new one

    assert await _index(real_db_session, project_id) == ("ready", new_head, {"Contract", "Lease"})


@pytest.mark.asyncio
async def test_rerun_skips_a_head_that_is_already_indexed(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    await _run(real_db_session, project_id)

    async def must_not_load(_load: Load) -> Graph:
        raise AssertionError("loaded again")

    await _run(real_db_session, project_id, around_load=must_not_load, job_try=2)
    assert (await _index(real_db_session, project_id))[0] == "ready"


@pytest.mark.asyncio
async def test_timeout_while_indexing_frees_the_branch(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    from ontokit.services.ontology_index import OntologyIndexService

    async def slow(self: OntologyIndexService, *_args: Any) -> int:
        await self.db.execute(text("SELECT pg_sleep(30)"))
        return 0

    # ARQ runs a job exactly this way: wait_for around the coroutine.
    with patch.object(OntologyIndexService, "_index_graph", slow), pytest.raises(TimeoutError):
        await asyncio.wait_for(_run(real_db_session, project_id), 1)
    assert (await _index(real_db_session, project_id))[0] == "failed"

    await _run(real_db_session, project_id)
    assert (await _index(real_db_session, project_id))[0] == "ready"
