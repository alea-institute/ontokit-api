"""The index lists the root classes of a large ontology in time, on real PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.project import Project
from ontokit.services.ontology_index import OntologyIndexService

CLASSES = 20_000
IRI = "http://example.test/ontology#C"
OWL_THING = "http://www.w3.org/2002/07/owl#Thing"


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncGenerator[UUID, None]:
    """Index classes C0 to C19999: C0 and C1 are roots, and each other class has a parent."""
    db, pid = real_db_session, uuid4()
    db.add(Project(id=pid, name="Large", owner_id="owner", source_file_path="o.ttl"))
    await db.flush()
    values = {"pid": pid, "iri": IRI, "last": CLASSES - 1, "thing": OWL_THING}
    await db.execute(
        text(
            "INSERT INTO indexed_entities (project_id, branch, iri, local_name, entity_type) "
            "SELECT CAST(:pid AS uuid), 'main', :iri || i, 'C' || i, 'class' FROM generate_series(0, :last) i"
        ),
        values,
    )
    await db.execute(
        text(
            "INSERT INTO indexed_hierarchy (project_id, branch, child_iri, parent_iri) "
            "SELECT CAST(:pid AS uuid), 'main', :iri || i, :iri || i / 10 FROM generate_series(2, :last) i "
            "UNION ALL SELECT CAST(:pid AS uuid), 'main', :iri || 1, :thing"
        ),
        values,
    )
    await db.commit()
    yield pid
    await db.rollback()
    await db.execute(delete(Project).where(Project.id == pid))
    await db.commit()


@pytest.mark.asyncio
async def test_root_classes_do_not_depend_on_sort_memory(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    """Little memory stands in for a larger ontology: 120,000 long IRIs outgrow the default."""
    db = real_db_session
    await db.execute(text("ANALYZE indexed_entities"))
    await db.execute(text("ANALYZE indexed_hierarchy"))
    await db.execute(text("SET LOCAL work_mem = '64kB'"))
    await db.execute(text("SET LOCAL statement_timeout = '4s'"))

    roots = await OntologyIndexService(db).get_root_classes(project_id, "main")

    assert [(root["iri"], root["child_count"]) for root in roots] == [
        (f"{IRI}0", 8),
        (f"{IRI}1", 10),
    ]
