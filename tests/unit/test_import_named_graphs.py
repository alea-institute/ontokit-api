"""A JSON-LD file keeps the statements of its named graphs when it is imported."""

import json

import pytest
from rdflib import OWL, RDF, RDFS, Graph, Literal, URIRef

from ontokit.services.ontology_extractor import OntologyMetadataExtractor

CONTEXT = {
    "owl": "http://www.w3.org/2002/07/owl#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "ex": "http://example.org/",
}
ONTOLOGY = URIRef("http://example.org/onto")
CLASSES = [
    {"@id": "ex:Dog", "@type": "owl:Class", "rdfs:subClassOf": {"@id": "ex:Animal"}},
    {"@id": "ex:Animal", "@type": "owl:Class", "rdfs:label": "Animal"},
]


def imported(document: object) -> tuple[Graph, int]:
    turtle, report = OntologyMetadataExtractor().normalize_to_turtle(
        json.dumps(document).encode(), "onto.jsonld", use_canonical=False
    )
    return Graph().parse(data=turtle, format="turtle"), report.triple_count


def test_named_graph_keeps_its_classes() -> None:
    """The ontology names the graph that holds its classes, as JSON-LD tools write it."""
    graph, count = imported(
        {"@context": CONTEXT, "@id": str(ONTOLOGY), "@type": "owl:Ontology", "@graph": CLASSES}
    )

    assert (ONTOLOGY, RDF.type, OWL.Ontology) in graph
    assert set(graph.subjects(RDF.type, OWL.Class)) == {
        URIRef("http://example.org/Dog"),
        URIRef("http://example.org/Animal"),
    }
    assert count == 5


def test_title_inside_a_named_graph_names_the_project() -> None:
    document = {
        "@context": CONTEXT,
        "@id": "ex:graph",
        "@graph": [{"@id": str(ONTOLOGY), "@type": "owl:Ontology", "rdfs:label": "Animals"}],
    }

    metadata = OntologyMetadataExtractor().extract_metadata(
        json.dumps(document).encode(), "onto.jsonld"
    )

    assert (metadata.ontology_iri, metadata.title) == (str(ONTOLOGY), "Animals")


@pytest.mark.parametrize("wrap", [False, True], ids=["graph-list", "single"])
def test_file_without_named_graphs_reads_as_before(wrap: bool) -> None:
    document = (
        {"@context": CONTEXT, "@graph": CLASSES}
        if not wrap
        else {"@context": CONTEXT, **CLASSES[1]}
    )

    graph, _ = imported(document)

    animal = URIRef("http://example.org/Animal")
    assert (animal, RDFS.label, Literal("Animal")) in graph
    assert dict(graph.namespaces())["ex"] == URIRef("http://example.org/")
