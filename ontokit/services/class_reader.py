"""Class queries for AI context and validation, answered from the branch as it is now."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import HTTPException
from rdflib import OWL, RDF, RDFS, URIRef
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.services.indexed_ontology import IndexedOntologyService
from ontokit.services.ontology import OntologyService, get_ontology_service
from ontokit.services.ontology_index import OntologyIndexService

if TYPE_CHECKING:
    from ontokit.git.bare_repository import BareGitRepositoryService


class GraphClassReader:
    """Answer the index's class queries, in its own shapes, from the loaded graph."""

    def __init__(self, ontology: OntologyService) -> None:
        self._ontology = ontology

    async def get_class_detail(
        self, project_id: UUID, branch: str, class_iri: str
    ) -> dict[str, Any] | None:
        detail = await self._ontology.get_class(project_id, class_iri, branch=branch)
        return None if detail is None else detail.model_dump(mode="json")

    async def get_class_children(
        self, project_id: UUID, branch: str, parent_iri: str
    ) -> list[dict[str, Any]]:
        nodes = await self._ontology.get_children_tree_nodes(project_id, parent_iri, branch=branch)
        return sorted(
            (node.model_dump(mode="json") for node in nodes), key=lambda node: node["label"].lower()
        )

    async def get_ancestor_iris(self, project_id: UUID, branch: str, class_iri: str) -> list[str]:
        graph = await self._ontology.get_graph(project_id, branch)
        # ``transitive_objects`` visits each class once, so a cycle in the ontology ends it.
        above = {
            ancestor
            for parent in graph.objects(URIRef(class_iri), RDFS.subClassOf)
            for ancestor in graph.transitive_objects(parent, RDFS.subClassOf)
        }
        return sorted(str(iri) for iri in above if isinstance(iri, URIRef) and iri != OWL.Thing)

    async def class_iris(self, project_id: UUID, branch: str) -> list[str]:
        graph = await self._ontology.get_graph(project_id, branch)
        return [str(s) for s in graph.subjects(RDF.type, OWL.Class) if isinstance(s, URIRef)]


ClassReader = OntologyIndexService | GraphClassReader


async def current_class_reader(
    db: AsyncSession, git: BareGitRepositoryService, project_id: UUID, branch: str
) -> ClassReader:
    """Return the index when it shows the branch head, else the branch's graph."""
    from ontokit.api.dependencies import load_project_graph

    ontology = get_ontology_service()
    indexed = IndexedOntologyService(ontology, db, git)
    if await indexed.index_shows_head(project_id, branch):
        return indexed.index
    try:
        await load_project_graph(project_id, branch, db)
    except HTTPException:
        # No such branch or file: the index's rows, if any, are all there is.
        return indexed.index
    return GraphClassReader(ontology)
