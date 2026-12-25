"""Lint rules know the classes that RDFS and OWL define for everyone."""

from __future__ import annotations

from uuid import uuid4

import pytest
from rdflib import Graph

from ontokit.services.linter import LintResult, OntologyLinter

PREFIXES = """@prefix : <http://example.org/o#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
"""


async def _lint(rule: str, turtle: str) -> list[LintResult]:
    graph = Graph().parse(data=PREFIXES + turtle, format="turtle")
    return await OntologyLinter({rule}).lint(graph, uuid4())


@pytest.mark.parametrize("universal", ["owl:Thing", "rdfs:Resource"])
@pytest.mark.parametrize("side", ["domain", "range"])
async def test_a_universal_domain_or_range_accepts_every_resource(
    universal: str, side: str
) -> None:
    turtle = """:C a owl:Class . :i a :C . :j a :C .
        :p a owl:ObjectProperty ; rdfs:%s %s . :i :p :j ."""

    assert await _lint(f"{side}-violation", turtle % (side, universal)) == []
    # A narrower class is still checked, also beside a universal one: RDFS requires both.
    for narrower in (":Other", f"{universal}, :Other"):
        assert len(await _lint(f"{side}-violation", turtle % (side, narrower))) == 1
    assert await _lint(f"{side}-violation", turtle % (side, f"{universal}, :C")) == []


@pytest.mark.parametrize(
    ("parent", "declaration"), [(":P", ":P a rdfs:Class ."), ("rdfs:Resource", "")]
)
async def test_a_parent_defined_in_rdfs_terms_is_defined(parent: str, declaration: str) -> None:
    turtle = f":C a owl:Class ; rdfs:subClassOf {parent} . {declaration}"

    assert await _lint("undefined-parent", turtle) == []
    assert len(await _lint("undefined-parent", ":C a owl:Class ; rdfs:subClassOf :Gone .")) == 1
