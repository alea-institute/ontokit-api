"""The undefined-prefix rule tells a full IRI from a prefixed name."""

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


@pytest.mark.parametrize(
    "iri",
    [
        "mailto:editor@example.org",
        "urn:isbn:9780134685991",
        "URN:uuid:6e8bc430-9c3a-11d9-9669-0800200c9a66",
        "tel:+1-612-555-0100",
        "tag:example.org,2026:term",
        "file:/srv/ontology.ttl",
        "ftp://example.org/ontology.ttl",
        "ipfs://bafybeigdyrzt",
        # Longer than lint_issues.subject_iri: reporting it failed the whole run.
        pytest.param("data:image/png;base64," + "A" * 3000, id="long data IRI"),
    ],
)
async def test_full_iri_has_no_undefined_prefix(iri: str) -> None:
    issues = await _lint(f":Term a owl:Class ; rdfs:seeAlso <{iri}> .", "undefined-prefix")

    assert issues == []


async def test_unexpanded_prefixed_name_is_still_reported() -> None:
    issues = await _lint(":Term a owl:Class ; rdfs:seeAlso <foo:Bar> .", "undefined-prefix")

    assert [(i.subject_iri, i.message) for i in issues] == [
        ("foo:Bar", "Prefix 'foo' is not defined")
    ]
