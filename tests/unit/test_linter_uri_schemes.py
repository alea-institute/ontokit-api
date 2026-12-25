"""undefined-prefix reports prefixed names, not complete IRIs of another scheme."""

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


async def test_complete_iris_of_other_schemes_have_no_prefix() -> None:
    issues = await _lint(
        "undefined-prefix",
        """<urn:uuid:0d2c> a owl:Class ;
            rdfs:seeAlso <mailto:editor@example.org>, <doi:10.1000/182>, <tel:+1-555-0100>,
                <file:///srv/o.ttl>, <ftp://example.org/o.ttl>, <URN:isbn:0451450523> .""",
    )

    assert issues == []


async def test_a_missing_prefix_is_still_reported() -> None:
    issues = await _lint("undefined-prefix", "<foo:Contract> a owl:Class .")

    assert [i.message for i in issues] == ["Prefix 'foo' is not defined"]
