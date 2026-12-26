"""Built-in classes need no declaration in the ontology that uses them."""

from rdflib import Graph

from ontokit.services.consistency_service import run_consistency_check

PREFIXES = """@prefix : <http://example.org/o#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
"""


def _flagged(turtle: str, rule_id: str) -> list[str]:
    graph = Graph().parse(data=PREFIXES + turtle, format="turtle")
    result = run_consistency_check(graph, "project", "main")
    return [issue.entity_iri for issue in result.issues if issue.rule_id == rule_id]


def test_individual_of_a_built_in_class_is_no_orphan() -> None:
    turtle = """:Ann a owl:NamedIndividual, owl:Thing .
    :Term a owl:NamedIndividual, skos:Concept ."""

    assert _flagged(turtle, "orphan_individual") == []


def test_individual_of_an_undeclared_class_is_still_an_orphan() -> None:
    turtle = ":Ann a owl:NamedIndividual, owl:Thing, :Person ."

    assert _flagged(turtle, "orphan_individual") == ["http://example.org/o#Ann"]
