"""duplicate-label compares different resources, and names the label they share."""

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


async def test_one_resource_with_a_label_in_two_languages_is_no_duplicate() -> None:
    issues = await _lint(
        "duplicate-label", ':A a owl:Class ; rdfs:label "Contract"@en, "Contract"@en-US .'
    )

    assert issues == []


async def test_message_names_the_shared_label_and_counts_each_resource_once() -> None:
    issues = await _lint(
        "duplicate-label",
        """:A a owl:Class ; rdfs:label "Zeta"@fr, "Lease"@en, "Lease"@en-US, "Alpha"@de .
        :B a owl:Class ; rdfs:label "Omega"@fr, "lease"@en, "Beta"@de .""",
    )

    assert {str(i.subject_iri)[-1]: i.message for i in issues} == {
        "A": "Label 'Lease' is shared with 1 other resource(s)",
        "B": "Label 'lease' is shared with 1 other resource(s)",
    }
    assert [
        i.details["duplicate_iris"] for i in issues if i.details and i.subject_iri[-1] == "A"
    ] == [["http://example.org/o#B"]]
