"""The ancestor query stays fast when classes share parents, with real PostgreSQL."""

from __future__ import annotations

from uuid import uuid4

import pytest
from rdflib import OWL, RDF, RDFS, Graph, Namespace
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.project import Project
from ontokit.services.ontology_index import OntologyIndexService

pytestmark = pytest.mark.integration

EX = Namespace("http://example.test/o#")
LEVELS = 40


@pytest.mark.asyncio
async def test_ancestors_visit_each_shared_class_once(real_db_session: AsyncSession) -> None:
    """Two parents per class at every level: 80 ancestors, but 2**40 paths to them."""
    db, project_id = real_db_session, uuid4()
    graph = Graph()
    for level in range(LEVELS + 1):
        for side in "ab":
            node = EX[f"L{level:02}{side}"]
            graph.add((node, RDF.type, OWL.Class))
            if level:
                graph.add((node, RDFS.subClassOf, EX[f"L{level - 1:02}a"]))
                graph.add((node, RDFS.subClassOf, EX[f"L{level - 1:02}b"]))
    db.add(Project(id=project_id, name="Shared", owner_id="owner"))
    await db.commit()
    index = OntologyIndexService(db)
    try:
        await index.full_reindex(project_id, "main", graph, "0" * 40)
        await db.commit()
        # Fail instead of hanging when the query walks every path.
        await db.execute(text("SET LOCAL statement_timeout = '5s'"))

        path = await index.get_ancestor_path(project_id, "main", str(EX[f"L{LEVELS}a"]))

        # One path, from the root down to the nearest parent.
        assert [node["iri"] for node in path] == [
            str(EX[f"L{level:02}a"]) for level in range(LEVELS)
        ]
    finally:
        await db.rollback()
        await db.execute(delete(Project).where(Project.id == project_id))
        await db.commit()
