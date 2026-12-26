"""References into an imported ontology are not dangling."""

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


def test_hash_and_slash_terms_of_an_import_are_known() -> None:
    turtle = """<http://example.org/o> a owl:Ontology ; owl:imports <http://other.example/base> .
    :A a owl:Class ; rdfs:subClassOf <http://other.example/base#Agent> .
    :B a owl:Class ; rdfs:subClassOf <http://other.example/base/Agent> ."""

    assert _flagged(turtle, "dangling_ref") == []


def test_similar_iri_that_is_not_imported_still_dangles() -> None:
    turtle = """<http://example.org/o> a owl:Ontology ; owl:imports <http://other.example/base> .
    :A a owl:Class ; rdfs:subClassOf <http://other.example/baseline#Agent> ."""

    assert _flagged(turtle, "dangling_ref") == ["http://example.org/o#A"]
