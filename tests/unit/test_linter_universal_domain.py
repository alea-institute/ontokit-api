"""A domain or range that covers every resource cannot be violated."""

from uuid import uuid4

import pytest
from rdflib import Graph

from ontokit.services.linter import LintResult, OntologyLinter

PREFIXES = """@prefix : <http://example.org/o#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
"""


async def _lint(turtle: str, *rules: str) -> list[LintResult]:
    graph = Graph().parse(data=PREFIXES + turtle, format="turtle")
    return await OntologyLinter(enabled_rules=set(rules)).lint(graph, uuid4())


USAGE = " :Person a owl:Class . :Ann a :Person ; :knows :Bob ; :age 5 . :Bob a :Person ."


@pytest.mark.parametrize("everything", ["owl:Thing", "rdfs:Resource"])
async def test_universal_domain_and_range_are_never_violated(everything: str) -> None:
    issues = await _lint(
        f":knows a owl:ObjectProperty ; rdfs:domain {everything} ; rdfs:range {everything} ."
        f" :age a owl:DatatypeProperty ; rdfs:domain {everything} ." + USAGE,
        "domain-violation",
        "range-violation",
    )

    assert issues == []


async def test_a_real_class_beside_owl_thing_still_applies() -> None:
    issues = await _lint(
        ":knows a owl:ObjectProperty ; rdfs:domain owl:Thing, :Robot ;"
        " rdfs:range owl:Thing, :Robot ." + USAGE,
        "domain-violation",
        "range-violation",
    )

    assert {i.rule_id for i in issues} == {"domain-violation", "range-violation"}
    for issue in issues:
        assert issue.details is not None
        expected = issue.details.get("expected_domains") or issue.details["expected_ranges"]
        assert expected == ["http://example.org/o#Robot"]
