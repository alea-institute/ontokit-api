"""An import reads the encodings that a file announces."""

import json

import pytest
from rdflib import RDFS, Graph, Literal

from ontokit.services.ontology_extractor import OntologyMetadataExtractor, OntologyParseError

TURTLE = '<http://example.org/Cafe> <http://www.w3.org/2000/01/rdf-schema#label> "Café" .'
JSON_LD = json.dumps(
    {"@id": "http://example.org/Cafe", str(RDFS.label): {"@value": "Café"}}, ensure_ascii=False
)


def rdf_xml(declaration: str) -> str:
    return (
        f"{declaration}"
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        'xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#">'
        '<rdf:Description rdf:about="http://example.org/Cafe">'
        "<rdfs:label>Café</rdfs:label></rdf:Description></rdf:RDF>"
    )


def declared(name: str, quote: str = '"') -> str:
    return rdf_xml(f"<?xml version={quote}1.0{quote} encoding={quote}{name}{quote}?>\n")


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("plain.ttl", TURTLE.encode()),
        ("mark.ttl", TURTLE.encode("utf-8-sig")),
        ("utf16.ttl", TURTLE.encode("utf-16")),
        ("mark.n3", TURTLE.encode("utf-8-sig")),
        ("mark.jsonld", JSON_LD.encode("utf-8-sig")),
        ("plain.jsonld", JSON_LD.encode()),
        ("plain.owl", rdf_xml("").encode()),
        ("mark.owl", declared("UTF-8").encode("utf-8-sig")),
        ("latin1.owl", declared("ISO-8859-1").encode("latin-1")),
        ("quotes.rdf", declared("iso-8859-1", "'").encode("latin-1")),
        ("windows.rdf", declared("windows-1252").encode("cp1252")),
        ("utf16.owl", declared("UTF-16").encode("utf-16")),
        ("utf32.owl", declared("UTF-32").encode("utf-32")),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_import_reads_the_announced_encoding(filename: str, content: bytes) -> None:
    extractor = OntologyMetadataExtractor()

    extractor.extract_metadata(content, filename)
    turtle, _ = extractor.normalize_to_turtle(content, filename)

    graph = Graph().parse(data=turtle, format="turtle")
    assert list(graph.objects(None, RDFS.label)) == [Literal("Café")]


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("latin1.ttl", TURTLE.encode("latin-1")),
        ("unknown.owl", declared("no-such-encoding").encode()),
        ("domain.owl", declared("punycode").encode()),
        ("wrong.owl", declared("UTF-8").encode("latin-1")),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_unreadable_text_is_a_parse_error(filename: str, content: bytes) -> None:
    with pytest.raises(OntologyParseError):
        OntologyMetadataExtractor().normalize_to_turtle(content, filename)
