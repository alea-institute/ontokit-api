"""Hierarchy rules treat a class declared as rdfs:Class like any other class."""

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


async def test_parent_declared_as_rdfs_class_is_defined() -> None:
    issues = await _lint(
        ":Agent a rdfs:Class . :Person a owl:Class ; rdfs:subClassOf :Agent .",
        "undefined-parent",
    )

    assert issues == []


async def test_undefined_parent_of_an_rdfs_class_is_reported() -> None:
    issues = await _lint(":Person a rdfs:Class ; rdfs:subClassOf :Agent .", "undefined-parent")

    assert [i.subject_iri for i in issues] == ["http://example.org/o#Person"]


async def test_cycle_of_rdfs_classes_is_reported() -> None:
    issues = await _lint(
        ":A a rdfs:Class ; rdfs:subClassOf :B . :B a rdfs:Class ; rdfs:subClassOf :A .",
        "circular-hierarchy",
    )

    assert len(issues) == 1


async def test_isolated_rdfs_class_is_an_orphan_once() -> None:
    issues = await _lint(":Lonely a rdfs:Class, owl:Class . :Alone a rdfs:Class .", "orphan-class")

    assert sorted(str(i.subject_iri) for i in issues) == [
        "http://example.org/o#Alone",
        "http://example.org/o#Lonely",
    ]
