"""Cardinality limits on an inverse property count incoming statements."""

from uuid import uuid4

from rdflib import Graph

from ontokit.services.linter import LintResult, OntologyLinter

PREFIXES = """@prefix : <http://example.org/o#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
"""


async def _lint(turtle: str, *rules: str) -> list[LintResult]:
    graph = Graph().parse(data=PREFIXES + turtle, format="turtle")
    return await OntologyLinter(enabled_rules=set(rules)).lint(graph, uuid4())


RESTRICTION = """:employs a owl:ObjectProperty .
:Employee a owl:Class ; rdfs:subClassOf
    [ a owl:Restriction ; owl:onProperty [ owl:inverseOf :employs ] ; {limit} ] .
:ann a :Employee .
"""


async def test_required_inverse_statement_that_exists_is_counted() -> None:
    issues = await _lint(
        RESTRICTION.format(limit="owl:minCardinality 1") + ":acme :employs :ann .",
        "cardinality-violation",
    )

    assert issues == []


async def test_too_many_inverse_statements_are_reported_with_the_property() -> None:
    issues = await _lint(
        RESTRICTION.format(limit="owl:maxCardinality 1")
        + ":acme :employs :ann . :apex :employs :ann .",
        "cardinality-violation",
    )

    assert [i.details for i in issues] == [
        {
            "property": "http://example.org/o#employs",
            "inverse": True,
            "max": 1,
            "actual": 2,
            "constraint_type": "max",
        }
    ]


async def test_named_property_details_stay_as_they_were() -> None:
    issues = await _lint(
        """:Employee a owl:Class ; rdfs:subClassOf
            [ a owl:Restriction ; owl:onProperty :badge ; owl:cardinality 1 ] .
        :ann a :Employee .""",
        "cardinality-violation",
    )

    assert [i.details for i in issues] == [
        {
            "property": "http://example.org/o#badge",
            "expected": 1,
            "actual": 0,
            "constraint_type": "exact",
        }
    ]
