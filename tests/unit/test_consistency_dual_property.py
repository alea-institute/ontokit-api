"""A property declared with two types is one property."""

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


def test_property_with_two_types_is_reported_once() -> None:
    turtle = ":knows a owl:ObjectProperty, rdf:Property, owl:DatatypeProperty ."

    for rule_id in ("unused_property", "empty_domain", "empty_range"):
        assert _flagged(turtle, rule_id) == ["http://example.org/o#knows"], rule_id
