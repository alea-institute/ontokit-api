"""The index lists more classes than one statement has parameters, on real PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.project import Project
from ontokit.services.ontology_index import OntologyIndexService

CHILDREN = 32_768  # One more than PostgreSQL's limit.
IRI = "http://example.test/ontology#C"
PARENT = "http://example.test/ontology#Parent"


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncGenerator[UUID, None]:
    db, pid = real_db_session, uuid4()
    db.add(Project(id=pid, name="Wide", owner_id="owner", source_file_path="o.ttl"))
    await db.flush()
    values = {"pid": pid, "iri": IRI, "last": CHILDREN}
    await db.execute(
        text(
            "INSERT INTO indexed_entities (project_id, branch, iri, local_name, entity_type) "
            "SELECT CAST(:pid AS uuid), 'main', :iri || i, 'C' || i, 'class' "
            "FROM generate_series(1, :last) i"
        ),
        values,
    )
    await db.execute(
        text(
            "INSERT INTO indexed_labels (entity_id, property_iri, value, lang) "
            "SELECT id, 'http://www.w3.org/2000/01/rdf-schema#label', 'Label ' || local_name, 'en' "
            "FROM indexed_entities WHERE project_id = CAST(:pid AS uuid)"
        ),
        {"pid": pid},
    )
    await db.commit()
    yield pid
    await db.rollback()
    await db.execute(delete(Project).where(Project.id == pid))
    await db.commit()


async def _put_all_under_the_parent(db: AsyncSession, project_id: UUID) -> None:
    await db.execute(
        text(
            "INSERT INTO indexed_hierarchy (project_id, branch, child_iri, parent_iri) "
            "SELECT project_id, branch, iri, :parent FROM indexed_entities "
            "WHERE project_id = CAST(:pid AS uuid)"
        ),
        {"pid": project_id, "parent": PARENT},
    )
    await db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("listing", ["roots", "children"])
async def test_every_class_comes_with_its_label(
    real_db_session: AsyncSession, project_id: UUID, listing: str
) -> None:
    index = OntologyIndexService(real_db_session)
    if listing == "children":
        await _put_all_under_the_parent(real_db_session, project_id)
    for table in ("indexed_entities", "indexed_labels", "indexed_hierarchy"):
        await real_db_session.execute(text(f"ANALYZE {table}"))  # As the index job does.
    if listing == "roots":
        nodes = await index.get_root_classes(project_id, "main")
    else:
        nodes = await index.get_class_children(project_id, "main", PARENT)

    assert len(nodes) == CHILDREN
    assert {node["label"] for node in nodes} == {f"Label C{i}" for i in range(1, CHILDREN + 1)}
