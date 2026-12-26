"""Duplicate detection against PostgreSQL, a batch of entities per statement."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.ontology_index import IndexedEntity, IndexedLabel
from ontokit.models.project import Project
from ontokit.services import duplicate_detection_service
from ontokit.services.duplicate_detection_service import find_duplicates_sql

from .conftest import needs_db

RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"


async def _project(db: AsyncSession, labels: list[tuple[str, str]]) -> UUID:
    """Index one entity per (label, entity type), named by its position."""
    project_id = uuid4()
    db.add(Project(id=project_id, name="Duplicates", owner_id="owner", is_public=False))
    await db.flush()
    for position, (label, entity_type) in enumerate(labels):
        entity_id = uuid4()
        db.add(
            IndexedEntity(
                id=entity_id,
                project_id=project_id,
                branch="main",
                iri=f"http://example.org/{position}",
                local_name=str(position),
                entity_type=entity_type,
            )
        )
        await db.flush()
        db.add(IndexedLabel(entity_id=entity_id, property_iri=RDFS_LABEL, value=label, lang="en"))
    await db.flush()
    return project_id


def _clusters(result: Any) -> set[frozenset[str]]:
    return {
        frozenset(entity.iri.rsplit("/", 1)[1] for entity in cluster.entities)
        for cluster in result.clusters
    }


@needs_db
async def test_statement_count_does_not_grow_with_the_entities(
    real_db_session: AsyncSession,
) -> None:
    labels = [(f"{uuid4().hex} {uuid4().hex}", "class") for _ in range(60)]
    project_id = await _project(real_db_session, labels)
    statements: list[str] = []
    connection = (await real_db_session.connection()).sync_connection
    assert connection is not None

    def count(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        statements.append(statement)

    event.listen(connection, "before_cursor_execute", count)
    try:
        await find_duplicates_sql(real_db_session, project_id, "main")
    finally:
        event.remove(connection, "before_cursor_execute", count)

    assert len(statements) <= 3


@needs_db
async def test_matches_cross_batches_but_not_types_or_projects(
    real_db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(duplicate_detection_service, "_SIMILAR_LABEL_BATCH", 2, raising=False)
    labels = [
        ("Commercial Lease Agreement", "class"),
        ("Bankruptcy Petition", "class"),
        ("Commercial Lease Agreements", "class"),
        ("Bankruptcy Petition", "property"),
        ("Trademark Registration", "class"),
        ("commercial lease agreement", "class"),
    ]
    project_id = await _project(real_db_session, labels)
    await _project(real_db_session, [("Trademark Registration", "class")])

    result = await find_duplicates_sql(real_db_session, project_id, "main")

    assert _clusters(result) == {frozenset({"0", "2", "5"})}
