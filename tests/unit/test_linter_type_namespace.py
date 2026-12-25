"""The missing-type-declaration rule finds the namespace that holds the terms."""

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


async def _untyped(turtle: str) -> set[str]:
    return {str(i.subject_iri) for i in await _lint(turtle, "missing-type-declaration")}


async def test_terms_beside_the_ontology_file_are_checked() -> None:
    # The layout of the OBO ontologies: neither "go.owl#" nor "go.owl/" holds a term.
    assert await _untyped(
        """<http://example.org/obo/go.owl> a owl:Ontology .
        <http://example.org/obo/GO_1> a owl:Class .
        <http://example.org/obo/GO_2> rdfs:label "Left behind" ."""
    ) == {"http://example.org/obo/GO_2"}


async def test_hash_and_slash_terms_of_one_ontology_are_both_checked() -> None:
    assert await _untyped(
        """<http://example.org/o> a owl:Ontology .
        <http://example.org/o#A> rdfs:label "A" . <http://example.org/o/B> rdfs:label "B" ."""
    ) == {"http://example.org/o#A", "http://example.org/o/B"}


async def test_foreign_terms_stay_out_when_the_ontology_has_its_own() -> None:
    assert (
        await _untyped(
            """<http://example.org/o> a owl:Ontology . :Own a owl:Class .
            <http://other.example/X> rdfs:label "X" . <http://other.example/Y> rdfs:label "Y" ."""
        )
        == set()
    )


async def test_annotations_on_another_ontology_are_not_untyped_terms() -> None:
    assert (
        await _untyped(
            """<http://example.org/notes> a owl:Ontology .
            <http://other.example/X> rdfs:label "X" . <http://other.example/Y> rdfs:label "Y" ."""
        )
        == set()
    )
