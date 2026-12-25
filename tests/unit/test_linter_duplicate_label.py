"""The duplicate-label rule compares resources, not label literals."""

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


async def test_one_resource_with_the_same_label_in_two_languages_is_no_duplicate() -> None:
    issues = await _lint(':Taxi a owl:Class ; rdfs:label "Taxi"@en, "Taxi"@de .', "duplicate-label")

    assert issues == []


async def test_same_label_in_two_languages_does_not_inflate_the_count() -> None:
    issues = await _lint(
        """:Cab a owl:Class ; rdfs:label "Taxi"@en, "Taxi"@de .
        :Taxi a owl:Class ; rdfs:label "Taxi"@en, "Taxi"@de .""",
        "duplicate-label",
    )

    assert {i.subject_iri for i in issues} == {
        "http://example.org/o#Cab",
        "http://example.org/o#Taxi",
    }
    for issue in issues:
        assert issue.details is not None and issue.details["total_duplicates"] == 1
        assert issue.message == "Label 'Taxi' is shared with 1 other resource(s)"


async def test_message_names_the_shared_label_not_another_one() -> None:
    # Many private labels, so an arbitrary pick almost never lands on the shared one.
    private = ", ".join(f'"Private {n}"@x-l{n}' for n in range(20))
    issues = await _lint(
        f""":Lease a owl:Class ; rdfs:label {private}, "Contract"@en .
        :Contract a owl:Class ; rdfs:label "Contract"@en .""",
        "duplicate-label",
    )

    assert len(issues) == 2
    for issue in issues:
        assert issue.message == "Label 'Contract' is shared with 1 other resource(s)"
        assert issue.details is not None and issue.details["label"] == "Contract"
