"""Rules that walk the class hierarchy work past Python's recursion limit."""

import sys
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


DEPTH = sys.getrecursionlimit() + 200
CHAIN = "".join(f":C{n} a owl:Class ; rdfs:subClassOf :C{n + 1} .\n" for n in range(DEPTH))
USAGE = f"""
:p a owl:ObjectProperty ; rdfs:domain :C{DEPTH} ; rdfs:range :C{DEPTH} .
:a a :C0 ; :p :b . :b a :C0 .
"""


async def test_deep_hierarchy_without_a_cycle_reports_nothing() -> None:
    issues = await _lint(CHAIN + USAGE, "circular-hierarchy", "domain-violation", "range-violation")

    assert issues == []


async def test_cycle_through_a_deep_hierarchy_is_reported_once_in_order() -> None:
    issues = await _lint(
        CHAIN + f":C{DEPTH} a owl:Class ; rdfs:subClassOf :C0 .", "circular-hierarchy"
    )

    assert len(issues) == 1
    details = issues[0].details
    assert details is not None and len(details["cycle_iris"]) == DEPTH + 1


async def test_cycle_behind_a_dead_end_keeps_only_the_path_of_the_cycle() -> None:
    issues = await _lint(
        """:A a owl:Class ; rdfs:subClassOf :Dead1, :B, :Dead2 .
        :Dead1 a owl:Class ; rdfs:subClassOf :Top . :Dead2 a owl:Class ; rdfs:subClassOf :Top .
        :Top a owl:Class . :B a owl:Class ; rdfs:subClassOf :Dead1, :A .""",
        "circular-hierarchy",
    )

    assert len(issues) == 1
    details = issues[0].details
    assert details is not None
    assert set(details["cycle_iris"]) == {"http://example.org/o#A", "http://example.org/o#B"}


async def test_domain_and_range_are_found_above_a_blank_node() -> None:
    issues = await _lint(
        """:A a owl:Class ; rdfs:subClassOf [ rdfs:subClassOf :D ] . :D a owl:Class .
        :p a owl:ObjectProperty ; rdfs:domain :D ; rdfs:range :D .
        :x a :A ; :p :x .""",
        "domain-violation",
        "range-violation",
    )

    assert issues == []
