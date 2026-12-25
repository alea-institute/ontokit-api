"""Restrictions and disjointness hold for instances of subclasses."""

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


EX = "http://example.org/o#"
HIERARCHY = """
:Employee a owl:Class ; rdfs:subClassOf
    [ a owl:Restriction ; owl:onProperty :badge ; owl:minCardinality 1 ] .
:Manager a owl:Class ; rdfs:subClassOf :Employee .
:Director a owl:Class ; rdfs:subClassOf :Manager .
"""


async def test_restriction_binds_instances_of_subclasses_once() -> None:
    issues = await _lint(
        HIERARCHY + ":ann a :Director, :Manager . :bob a :Director ; :badge 7 .",
        "cardinality-violation",
    )

    assert [i.subject_iri for i in issues] == [EX + "ann"]


async def test_restriction_does_not_bind_instances_of_a_superclass() -> None:
    issues = await _lint(
        HIERARCHY + ":Employee rdfs:subClassOf :Person . :ann a :Person .",
        "cardinality-violation",
    )

    assert issues == []


async def test_types_below_disjoint_classes_conflict() -> None:
    issues = await _lint(
        """:Person a owl:Class ; owl:disjointWith :Company .
        :Lawyer a owl:Class ; rdfs:subClassOf :Person .
        :Firm a owl:Class ; rdfs:subClassOf :Company .
        :x a :Lawyer, :Firm . :y a :Lawyer .""",
        "disjoint-violation",
    )

    assert [i.subject_iri for i in issues] == [EX + "x"]
    details = issues[0].details
    assert details is not None
    assert (details["class1"], details["class2"]) == (EX + "Company", EX + "Person")
    assert set(details["all_types"]) == {EX + "Lawyer", EX + "Firm"}


async def test_asserted_types_are_named_when_they_conflict_themselves() -> None:
    issues = await _lint(
        """:Lawyer a owl:Class ; rdfs:subClassOf :Agent ; owl:disjointWith :Zone, :Agent .
        :x a :Lawyer, :Zone .""",
        "disjoint-violation",
    )

    assert len(issues) == 1
    details = issues[0].details
    assert details is not None
    assert {details["class1"], details["class2"]} == {EX + "Lawyer", EX + "Zone"}
