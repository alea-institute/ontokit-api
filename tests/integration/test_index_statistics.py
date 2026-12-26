"""PostgreSQL knows the size of a large index as soon as it is ready."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from rdflib import OWL, RDF, RDFS, Graph, URIRef
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.project import Project
from ontokit.services.ontology_index import OntologyIndexService

CLASSES = 3_000
IRI = "http://example.test/ontology#C"


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncGenerator[UUID, None]:
    db, pid = real_db_session, uuid4()
    db.add(Project(id=pid, name="Large", owner_id="owner", source_file_path="o.ttl"))
    await db.commit()
    yield pid
    await db.rollback()
    await db.execute(delete(Project).where(Project.id == pid))
    await db.commit()


async def _expected_rows(db: AsyncSession, table: str, project_id: UUID) -> int:
    """Ask the planner how many rows it expects for the project."""
    plan = await db.scalar(
        text(
            f"EXPLAIN (FORMAT JSON) SELECT * FROM {table} "
            f"WHERE project_id = '{project_id}' AND branch = 'main'"
        )
    )
    node = plan[0]["Plan"]
    return int(node["Plan Rows"])


@pytest.mark.asyncio
async def test_planner_knows_the_rows_of_a_new_index(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    """With an estimate of one row it compares every class with every parent link."""
    db = real_db_session
    graph = Graph()
    for number in range(CLASSES):
        iri = URIRef(f"{IRI}{number}")
        graph.add((iri, RDF.type, OWL.Class))
        if number:
            graph.add((iri, RDFS.subClassOf, URIRef(f"{IRI}{number // 10}")))
    service = OntologyIndexService(db)

    await service.full_reindex(project_id, "main", graph, "commit")

    for table in ("indexed_entities", "indexed_hierarchy"):
        assert CLASSES / 2 < await _expected_rows(db, table, project_id) < CLASSES * 2
    children = await service.get_class_children(project_id, "main", f"{IRI}7")
    assert [child["child_count"] for child in children] == [10] * 10
