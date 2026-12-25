"""cardinality-violation counts the right side of an inverse property."""

from __future__ import annotations

from uuid import uuid4

from rdflib import Graph

from ontokit.services.linter import LintResult, OntologyLinter

PREFIXES = """@prefix : <http://example.org/o#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
"""


async def _lint(rule: str, turtle: str) -> list[LintResult]:
    graph = Graph().parse(data=PREFIXES + turtle, format="turtle")
    return await OntologyLinter({rule}).lint(graph, uuid4())


RESTRICTION = """:Child a owl:Class ; rdfs:subClassOf [ a owl:Restriction ;
    owl:onProperty [ owl:inverseOf :parentOf ] ; owl:minCardinality 1 ; owl:maxCardinality 2 ] .
:kid a :Child .
"""


async def test_inverse_property_values_are_counted() -> None:
    assert await _lint("cardinality-violation", RESTRICTION + ":mum :parentOf :kid .") == []


async def test_inverse_property_violations_name_the_property() -> None:
    none = await _lint("cardinality-violation", RESTRICTION)
    three = await _lint(
        "cardinality-violation",
        RESTRICTION + ":a :parentOf :kid . :b :parentOf :kid . :c :parentOf :kid .",
    )

    assert [i.message for i in none + three] == [
        "Cardinality violation: min 1, found 0",
        "Cardinality violation: max 2, found 3",
    ]
    assert {i.details["property"] for i in none + three if i.details} == {
        "http://example.org/o#parentOf"
    }
