"""Duplicate detection without an index must not answer "no duplicates": real PostgreSQL."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from rdflib import Graph
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.ontology_index import OntologyIndexStatus
from ontokit.models.project import Project
from ontokit.services.ontology_index import OntologyIndexService
from ontokit.worker import run_duplicate_detection_task

TWINS = """@prefix : <http://example.org/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
:A a owl:Class ; rdfs:label "Lease agreement" .
:B a owl:Class ; rdfs:label "Lease agreement" .
"""


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncGenerator[UUID, None]:
    pid = uuid4()
    real_db_session.add(Project(id=pid, name="Twins", owner_id="owner", source_file_path="o.ttl"))
    await real_db_session.commit()
    yield pid
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == pid))
    await real_db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "starts_indexing"), [(None, True), ("failed", True), ("indexing", False)]
)
async def test_missing_index_is_a_failure_not_an_empty_result(
    real_db_session: AsyncSession, project_id: UUID, state: str | None, starts_indexing: bool
) -> None:
    if state is not None:
        real_db_session.add(
            OntologyIndexStatus(
                project_id=project_id, branch="main", status=state, updated_at=datetime.now(UTC)
            )
        )
        await real_db_session.commit()
    redis = AsyncMock()

    with pytest.raises(ValueError, match="not ready yet"):
        await run_duplicate_detection_task(
            {"db": real_db_session, "redis": redis}, str(project_id), "main", 0.85, "job"
        )

    [status] = redis.set.await_args_list  # the failure, and no cached "no duplicates"
    assert json.loads(status.args[1])["state"] == "failed"
    assert redis.enqueue_job.await_count == int(starts_indexing)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["ready", "indexing", "failed"])
async def test_index_that_was_ready_once_still_answers(
    real_db_session: AsyncSession, project_id: UUID, state: str
) -> None:
    graph = Graph().parse(data=TWINS, format="turtle")
    await OntologyIndexService(real_db_session).full_reindex(project_id, "main", graph, "a" * 40)
    await real_db_session.execute(
        update(OntologyIndexStatus)
        .where(OntologyIndexStatus.project_id == project_id)
        .values(status=state)
    )
    await real_db_session.commit()

    result = await run_duplicate_detection_task(
        {"db": real_db_session, "redis": AsyncMock()}, str(project_id), "main"
    )
    assert result["clusters_found"] == 1
