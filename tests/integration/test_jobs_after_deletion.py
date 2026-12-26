"""Index and embedding jobs whose branch or project is gone, on PostgreSQL and git."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.core.config import settings
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.embedding import EmbeddingJob
from ontokit.models.project import Project
from ontokit.services.ontology import OntologyService
from ontokit.worker import (
    run_batch_entity_embed_task,
    run_embedding_generation_task,
    run_ontology_index_task,
    run_single_entity_embed_task,
)

ONTOLOGY = b"<http://example.test/A> a <http://www.w3.org/2002/07/owl#Class> .\n"
IRI = "http://example.test/A"
JOB_ID = "00000000-0000-4000-8000-00000000e4b0"
Job = Callable[[dict[str, Any], str, str], Awaitable[dict[str, Any]]]

JOBS: dict[str, Job] = {
    "index": lambda ctx, project, branch: run_ontology_index_task(ctx, project, branch),
    "embed-all": lambda ctx, project, branch: run_embedding_generation_task(
        ctx, project, branch, JOB_ID
    ),
    "embed-one": lambda ctx, project, branch: run_single_entity_embed_task(
        ctx, project, branch, IRI
    ),
    "embed-some": lambda ctx, project, branch: run_batch_entity_embed_task(
        ctx, project, branch, [IRI]
    ),
}


@pytest_asyncio.fixture
async def project_id(
    real_db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[UUID, None]:
    monkeypatch.setattr(settings, "git_repos_base_path", str(tmp_path))
    pid = uuid4()
    real_db_session.add(Project(id=pid, name="Jobs", owner_id="owner", source_file_path="o.ttl"))
    await real_db_session.commit()
    git = BareGitRepositoryService()
    git.initialize_repository(pid, ONTOLOGY, "o.ttl")
    git.create_branch(pid, "draft", "main")
    yield pid
    await real_db_session.rollback()
    await real_db_session.execute(delete(EmbeddingJob).where(EmbeddingJob.id == UUID(JOB_ID)))
    await real_db_session.execute(delete(Project).where(Project.id == pid))
    await real_db_session.commit()


def _context(db: AsyncSession) -> dict[str, Any]:
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    return {"db": db, "redis": AsyncMock(), "session_factory": factory}


async def _delete_project(db: AsyncSession, project_id: UUID) -> None:
    """Delete from another session, as a request does while the job runs."""
    async with AsyncSession(db.bind) as other:
        await other.execute(delete(Project).where(Project.id == project_id))
        await other.commit()
    BareGitRepositoryService().delete_repository(project_id)


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]


@pytest.mark.parametrize("job", JOBS)
async def test_job_of_a_deleted_branch_ends_quietly(
    real_db_session: AsyncSession, project_id: UUID, caplog: pytest.LogCaptureFixture, job: str
) -> None:
    BareGitRepositoryService().delete_branch(project_id, "draft", force=True)

    result = await JOBS[job](_context(real_db_session), str(project_id), "draft")

    assert (result["status"], result["reason"]) == ("skipped", "Branch draft was deleted")
    assert _errors(caplog) == []


@pytest.mark.parametrize("job", JOBS)
async def test_job_of_a_deleted_project_ends_quietly(
    real_db_session: AsyncSession, project_id: UUID, caplog: pytest.LogCaptureFixture, job: str
) -> None:
    await _delete_project(real_db_session, project_id)

    result = await JOBS[job](_context(real_db_session), str(project_id), "main")

    assert (result["status"], result["reason"]) == ("skipped", "The project was deleted")
    assert _errors(caplog) == []
    assert not BareGitRepositoryService().repository_exists(project_id)


async def test_project_deleted_while_its_index_is_built(
    real_db_session: AsyncSession,
    project_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    load = OntologyService.load_from_git

    async def load_then_delete(self: OntologyService, *args: Any) -> Any:
        graph = await load(self, *args)
        await _delete_project(real_db_session, project_id)
        return graph

    monkeypatch.setattr(OntologyService, "load_from_git", load_then_delete)
    context = _context(real_db_session)

    result = await run_ontology_index_task(context, str(project_id), "main")

    assert result["status"] == "skipped"
    assert _errors(caplog) == []
    # Whoever watches the index still hears that it ended.
    events = [json.loads(call.args[1]) for call in context["redis"].publish.await_args_list]
    assert [event["type"] for event in events] == ["index_started", "index_failed"]
    assert events[-1]["error"] == "The project was deleted"


@pytest.mark.parametrize("job", JOBS)
async def test_real_failure_stays_loud(
    real_db_session: AsyncSession,
    project_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    job: str,
) -> None:
    monkeypatch.setattr(
        OntologyService, "load_from_git", AsyncMock(side_effect=RuntimeError("disk error"))
    )

    with pytest.raises(RuntimeError, match="disk error"):
        await JOBS[job](_context(real_db_session), str(project_id), "main")

    assert any("disk error" in message for message in _errors(caplog))


async def test_lost_repository_stays_loud(
    real_db_session: AsyncSession, project_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The project is still there, so somebody has to look at this."""
    BareGitRepositoryService().delete_repository(project_id)
    monkeypatch.setattr(
        OntologyService, "load_from_storage", AsyncMock(side_effect=RuntimeError("no file"))
    )

    with pytest.raises(RuntimeError, match="no file"):
        await run_ontology_index_task(_context(real_db_session), str(project_id), "main")


async def test_embedding_job_of_a_deleted_branch_is_not_left_running(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    real_db_session.add(
        EmbeddingJob(id=UUID(JOB_ID), project_id=project_id, branch="draft", status="pending")
    )
    await real_db_session.commit()
    BareGitRepositoryService().delete_branch(project_id, "draft", force=True)

    await JOBS["embed-all"](_context(real_db_session), str(project_id), "draft")

    async with AsyncSession(real_db_session.bind) as other:
        job_status = await other.scalar(
            select(EmbeddingJob.status).where(EmbeddingJob.id == UUID(JOB_ID))
        )
    assert job_status == "failed"
