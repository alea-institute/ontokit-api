"""The class tree names classes alike, whether the index or the graph answers."""

from __future__ import annotations

from uuid import uuid4

import pytest
from rdflib import Graph
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.project import Project
from ontokit.schemas.owl_class import OWLClassTreeNode
from ontokit.services.ontology import OntologyService
from ontokit.services.ontology_index import OntologyIndexService

NS = "http://example.test/o#"
TURTLE = f"""@prefix : <{NS}> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
:Root a owl:Class ; rdfs:label "Wurzel"@de, "Racine"@fr, "Root"@en, "Raiz"@pt, "Radice"@it .
:C1 a owl:Class ; rdfs:subClassOf :Root ;
    rdfs:label "Vertrag"@de, "Contrat"@fr, "Contract"@en, "Contrato"@pt, "Contratto"@it .
:C2 a owl:Class ; rdfs:subClassOf :Root ; skos:prefLabel "Lease"@en .
:C3 a owl:Class ; rdfs:subClassOf :Root .
"""


def _labels(nodes: list[OWLClassTreeNode]) -> dict[str, str]:
    return {str(node.iri).removeprefix(NS): node.label for node in nodes}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("preferences", "root", "children"),
    [
        (None, "Root", {"C1": "Contract", "C2": "Lease", "C3": "C3"}),
        (["rdfs:label@de"], "Wurzel", {"C1": "Vertrag", "C2": "C2", "C3": "C3"}),
    ],
    ids=["default", "german"],
)
async def test_tree_labels_match_the_index(
    real_db_session: AsyncSession,
    preferences: list[str] | None,
    root: str,
    children: dict[str, str],
) -> None:
    db, project_id = real_db_session, uuid4()
    graph = Graph().parse(data=TURTLE, format="turtle")
    ontology, index = OntologyService(), OntologyIndexService(db)
    ontology.set_graph(project_id, "main", graph)
    db.add(Project(id=project_id, name="Labels", owner_id="owner"))
    await db.commit()
    try:
        await index.full_reindex(project_id, "main", graph, "0" * 40)
        indexed = await index.get_class_children(project_id, "main", NS + "Root", preferences)

        roots = await ontology.get_root_tree_nodes(project_id, preferences)
        nodes = await ontology.get_children_tree_nodes(project_id, NS + "Root", preferences)
        path = await ontology.get_ancestor_path(project_id, NS + "C1", preferences)

        assert {row["iri"].removeprefix(NS): row["label"] for row in indexed} == children
        assert _labels(nodes) == children
        assert _labels(roots) == _labels(path) == {"Root": root}
    finally:
        await db.rollback()
        await db.execute(delete(Project).where(Project.id == project_id))
        await db.commit()
