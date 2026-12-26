"""An OWL/XML file is refused with advice instead of imported as nonsense."""

import pytest
from rdflib import OWL, RDF, Graph, URIRef

from ontokit.services.ontology_extractor import OntologyMetadataExtractor, OntologyParseError

DECLARATION = '<?xml version="1.0"?>\n'
OWL_XML = (
    '<Ontology xmlns="http://www.w3.org/2002/07/owl#" ontologyIRI="http://example.org/onto">'
    '<Declaration><Class IRI="#Animal"/></Declaration></Ontology>'
)
RDF_XML = (
    '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
    'xmlns:owl="http://www.w3.org/2002/07/owl#">'
    '<owl:Class rdf:about="http://example.org/Animal"/></rdf:RDF>'
)
# RDF/XML allows one node to stand alone, without rdf:RDF around it.
BARE_ONTOLOGY = (
    '<owl:Ontology xmlns:owl="http://www.w3.org/2002/07/owl#" '
    'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" rdf:about="http://example.org/onto"/>'
)


@pytest.mark.parametrize("filename", ["onto.owx", "onto.owl", "onto.rdf"])
@pytest.mark.parametrize("prolog", [DECLARATION, "", DECLARATION + f"<!-- {'x' * 70_000} -->"])
def test_owl_xml_is_refused_with_advice(filename: str, prolog: str) -> None:
    extractor = OntologyMetadataExtractor()

    for read in (extractor.extract_metadata, extractor.normalize_to_turtle):
        with pytest.raises(
            OntologyParseError, match="^This file is in OWL/XML format.*RDF/XML or Turtle"
        ):
            read((prolog + OWL_XML).encode(), filename)


@pytest.mark.parametrize("filename", ["onto.owx", "onto.owl"])
def test_rdf_xml_still_imports(filename: str) -> None:
    turtle, _ = OntologyMetadataExtractor().normalize_to_turtle(
        (DECLARATION + RDF_XML).encode(), filename
    )

    graph = Graph().parse(data=turtle, format="turtle")
    assert (URIRef("http://example.org/Animal"), RDF.type, OWL.Class) in graph


def test_rdf_xml_ontology_without_a_wrapper_still_imports() -> None:
    metadata = OntologyMetadataExtractor().extract_metadata(BARE_ONTOLOGY.encode(), "onto.owl")

    assert metadata.ontology_iri == "http://example.org/onto"


@pytest.mark.parametrize(
    "content",
    [
        "<rdfs:label>Zoo</rdfs:label>",
        '<owl:versionInfo>1</owl:versionInfo><rdfs:label xml:lang="en">Zoo</rdfs:label>',
        "",
    ],
)
def test_rdf_xml_ontology_without_a_name_still_imports(content: str) -> None:
    anonymous = (
        '<owl:Ontology xmlns:owl="http://www.w3.org/2002/07/owl#" '
        f'xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#">{content}</owl:Ontology>'
    )
    extractor = OntologyMetadataExtractor()

    metadata = extractor.extract_metadata(anonymous.encode(), "onto.owl")
    turtle, _ = extractor.normalize_to_turtle(anonymous.encode(), "onto.owl")

    assert metadata.title == ("Zoo" if content else None)
    assert (None, RDF.type, OWL.Ontology) in Graph().parse(data=turtle, format="turtle")


@pytest.mark.parametrize("child", ["Prefix", "Import", "Annotation", "Declaration", "SubClassOf"])
def test_owl_xml_ontology_without_a_name_is_refused(child: str) -> None:
    anonymous = f'<Ontology xmlns="http://www.w3.org/2002/07/owl#"><{child}/></Ontology>'

    with pytest.raises(OntologyParseError, match="^This file is in OWL/XML format"):
        OntologyMetadataExtractor().extract_metadata(anonymous.encode(), "onto.owl")
