"""missing-type-declaration covers both name forms of one ontology."""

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


async def test_hash_and_slash_names_are_both_checked() -> None:
    issues = await _lint(
        "missing-type-declaration",
        """<http://example.org/o> a owl:Ontology .
        :Hash rdfs:label "a" . <http://example.org/o/Slash> rdfs:label "b" .
        <http://elsewhere.example/X> rdfs:label "c" .""",
    )

    assert {i.subject_iri for i in issues} == {
        "http://example.org/o#Hash",
        "http://example.org/o/Slash",
    }
