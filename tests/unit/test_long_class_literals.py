"""A class whose ontology text outgrows display limits must stay readable."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from rdflib import Graph, Literal, URIRef
from rdflib.namespace import OWL, RDF, RDFS, SKOS

from ontokit.api.routes.projects import get_git, get_indexed_ontology, get_ontology, get_service
from ontokit.main import app
from ontokit.schemas.project import ProjectResponse
from ontokit.services.indexed_ontology import IndexedOntologyService
from ontokit.services.ontology import OntologyService

PROJECT_ID = uuid.uuid4()
CLASS_IRI = "http://example.org/Contract"
LONG_TEXT = "d" * 20_000
LONG_TAG = "sl-rozaj-biske"


@pytest.mark.parametrize("index_ready", [False, True], ids=["graph", "index"])
def test_class_detail_returns_long_text_and_language_tags(
    authed_client: tuple[TestClient, AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
    index_ready: bool,
) -> None:
    client, _ = authed_client
    graph = Graph()
    subject = URIRef(CLASS_IRI)
    graph.add((subject, RDF.type, OWL.Class))
    graph.add((subject, RDFS.label, Literal("Pogodba", lang=LONG_TAG)))
    graph.add((subject, RDFS.comment, Literal(LONG_TEXT, lang="en")))
    graph.add((subject, SKOS.definition, Literal(LONG_TEXT, lang="en")))
    ontology = OntologyService()
    ontology.set_graph(PROJECT_ID, "main", graph)

    indexed = IndexedOntologyService(ontology, AsyncMock())
    indexed._should_use_index = AsyncMock(return_value=index_ready)  # type: ignore[method-assign]
    indexed._enqueue_reindex_if_stale = AsyncMock()  # type: ignore[method-assign]
    indexed.index.get_class_detail = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "iri": CLASS_IRI,
            "labels": [{"value": "Pogodba", "lang": LONG_TAG}],
            "comments": [{"value": LONG_TEXT, "lang": "en"}],
            "deprecated": False,
            "parent_iris": [],
            "parent_labels": {},
            "equivalent_iris": None,
            "disjoint_iris": None,
            "child_count": 0,
            "instance_count": None,
            "annotations": [
                {
                    "property_iri": str(SKOS.definition),
                    "property_label": "skos:definition",
                    "values": [{"value": LONG_TEXT, "lang": "en"}],
                }
            ],
        }
    )

    project = ProjectResponse(
        id=PROJECT_ID,
        name="Project",
        is_public=True,
        owner_id="test-user-id",
        created_at=datetime.now(UTC),
        member_count=1,
        user_role="owner",
        source_file_path="ontology.ttl",
    )
    git = MagicMock()
    git.get_default_branch.return_value = "main"
    overrides = {
        get_service: lambda: MagicMock(get=AsyncMock(return_value=project)),
        get_git: lambda: git,
        get_ontology: lambda: ontology,
        get_indexed_ontology: lambda: indexed,
    }
    for dependency, override in overrides.items():
        monkeypatch.setitem(app.dependency_overrides, dependency, override)

    response = client.get(f"/api/v1/projects/{PROJECT_ID}/ontology/classes/{CLASS_IRI}")

    assert response.status_code == 200
    body = response.json()
    assert body["labels"] == [{"value": "Pogodba", "lang": LONG_TAG}]
    assert body["comments"] == [{"value": LONG_TEXT, "lang": "en"}]
    assert {"value": LONG_TEXT, "lang": "en"} in [
        value for annotation in body["annotations"] for value in annotation["values"]
    ]
