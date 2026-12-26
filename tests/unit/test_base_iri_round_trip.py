"""Writing an ontology against its own IRI keeps every IRI as it was."""

from __future__ import annotations

from uuid import uuid4

import pytest
from rdflib import OWL, RDF, RDFS, Graph, Literal, URIRef
from rdflib.compare import isomorphic

from ontokit.git.bare_repository import serialize_deterministic
from ontokit.services.ontology import OntologyService
from ontokit.services.ontology_extractor import OntologyMetadataExtractor, OntologyMetadataUpdater

# Each ontology IRI, with names that start with it.
CASES = {
    "hash": ("http://www.w3.org/ns/org#", ["Unit", "Unit/part", "a:b", "42"]),
    "hash-in-the-middle": ("http://example.org/o#core", ["Unit", "/Unit"]),
    "no-separator": ("http://example.org/onto", ["logy", "#Unit", "/2.0", "?v=1", "-v2"]),
    "slash": ("http://example.org/onto/", ["Unit", "a:b", "../up", "/twice", ".", "?q", "#x"]),
    "query": ("http://example.org/o?id=1", ["0", "&x=2", "#Unit"]),
    "query-with-slash": ("http://example.org/o?path=/", ["Unit", "#Unit"]),
    "urn": ("urn:example:onto", ["Unit", ":Unit", "#Unit"]),
}


def ontology(iri: str, names: list[str], *, prefix: bool) -> Graph:
    graph = Graph()
    if prefix:
        graph.bind("", iri)
    graph.add((URIRef(iri), RDF.type, OWL.Ontology))
    graph.add((URIRef(iri), RDFS.label, Literal("Before")))
    for name in names:
        graph.add((URIRef(iri + name), RDF.type, OWL.Class))
        graph.add((URIRef(iri + name), RDFS.subClassOf, URIRef(iri + names[0])))
        graph.add((URIRef(iri + name), URIRef(iri + "note"), Literal(name)))
    return graph


@pytest.fixture(params=CASES)
def graph(request: pytest.FixtureRequest) -> Graph:
    return ontology(*CASES[request.param], prefix=True)


def read(content: str | bytes, format: str = "turtle") -> Graph:
    return Graph().parse(data=content, format=format)


@pytest.mark.parametrize("prefix", [True, False], ids=["prefix", "no-prefix"])
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("canonical", [True, False])
def test_import_keeps_every_iri(case: str, prefix: bool, canonical: bool) -> None:
    source = ontology(*CASES[case], prefix=prefix)

    turtle, _ = OntologyMetadataExtractor().normalize_to_turtle(
        source.serialize(format="nt").encode(), "source.ttl", use_canonical=canonical
    )

    assert isomorphic(read(turtle), source)


def test_deterministic_writes_keep_every_iri(graph: Graph) -> None:
    assert isomorphic(read(serialize_deterministic(graph)), graph)


def test_rename_changes_only_the_title(graph: Graph) -> None:
    renamed, _ = OntologyMetadataUpdater().update_metadata(
        graph.serialize(format="nt").encode(), "source.ttl", new_title="After"
    )

    subject = next(graph.subjects(RDF.type, OWL.Ontology))
    graph.set((subject, RDFS.label, Literal("After")))
    assert isomorphic(read(renamed), graph)


@pytest.mark.asyncio
@pytest.mark.parametrize("format", ["turtle", "xml", "json-ld"])
async def test_export_keeps_every_iri(graph: Graph, format: str) -> None:
    service, project_id = OntologyService(), uuid4()
    service.set_graph(project_id, "main", graph)

    exported = await service.serialize(project_id, format)

    assert isomorphic(read(exported, format), graph)


def test_short_names_that_resolve_stay_short() -> None:
    """Files that were written correctly before must not change."""
    source = ontology("http://example.org/onto/", ["Unit"], prefix=False)

    turtle = serialize_deterministic(source)

    assert "@base <http://example.org/onto/> ." in turtle
    assert "<> a owl:Ontology" in turtle
    assert "<Unit> a owl:Class" in turtle


@pytest.mark.parametrize("name", ["author's", "x?y=1", "a&b", "a,b", "a~b", "a=b", "caf%C3%A9"])
def test_property_with_an_unusual_name_stays_readable(name: str) -> None:
    source = ontology("http://example.org/onto/", ["Unit"], prefix=False)
    source.add(
        (URIRef("http://example.org/A"), URIRef(f"http://example.org/onto/{name}"), OWL.Thing)
    )

    turtle = serialize_deterministic(source)

    assert f"<{name}> owl:Thing" in turtle
    assert isomorphic(read(turtle), source)
