"""Tests for cross-reference service (ontokit/services/cross_reference_service.py)."""

from unittest.mock import call, patch

import pytest
from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.namespace import OWL, RDF, RDFS

from ontokit.services.cross_reference_service import get_cross_references

EX = Namespace("http://example.org/")


def test_find_references_to_class() -> None:
    """Class used as range and domain should be found."""
    g = Graph()
    g.add((EX.Person, RDF.type, OWL.Class))
    g.add((EX.Person, RDFS.label, Literal("Person")))
    g.add((EX.worksFor, RDF.type, OWL.ObjectProperty))
    g.add((EX.worksFor, RDFS.domain, EX.Person))
    g.add((EX.knows, RDF.type, OWL.ObjectProperty))
    g.add((EX.knows, RDFS.range, EX.Person))

    result = get_cross_references(g, str(EX.Person))
    assert result.target_iri == str(EX.Person)
    assert result.total == 2

    contexts = {grp.context for grp in result.groups}
    assert "domain_iris" in contexts
    assert "range_iris" in contexts


def test_no_references() -> None:
    """Unreferenced entity should return empty groups."""
    g = Graph()
    g.add((EX.Isolated, RDF.type, OWL.Class))

    result = get_cross_references(g, str(EX.Isolated))
    assert result.total == 0
    assert len(result.groups) == 0


def test_references_with_blank_node() -> None:
    """Blank node owner resolution: reference via OWL restriction traced to named class."""
    g = Graph()
    g.add((EX.Animal, RDF.type, OWL.Class))
    g.add((EX.Animal, RDFS.label, Literal("Animal")))
    g.add((EX.Dog, RDF.type, OWL.Class))

    # Create an OWL restriction (blank node) that references EX.Animal
    restriction = BNode()
    g.add((restriction, RDF.type, OWL.Restriction))
    g.add((restriction, OWL.someValuesFrom, EX.Animal))
    # Dog subClassOf the restriction (blank node)
    g.add((EX.Dog, RDFS.subClassOf, restriction))

    result = get_cross_references(g, str(EX.Animal))
    # Should find EX.Dog as the owner of the blank node reference
    assert result.total >= 1
    all_source_iris = [ref.source_iri for grp in result.groups for ref in grp.references]
    assert str(EX.Dog) in all_source_iris


@pytest.mark.parametrize(
    ("predicate", "declared_annotation", "expected_context"),
    [
        pytest.param(EX.ignored, False, None, id="ignored"),
        pytest.param(OWL.someValuesFrom, True, "some_values_from", id="mapped-predicate"),
        pytest.param(EX.annotation, True, "annotation_value", id="declared-annotation"),
    ],
)
def test_nested_blank_node_reference_walk(
    predicate: URIRef, declared_annotation: bool, expected_context: str | None
) -> None:
    """Only predicates that qualify as references need an owner walk."""
    graph = Graph()
    outer, middle, inner = BNode(), BNode(), BNode()
    graph.add((EX.Owner, RDF.type, OWL.Class))
    graph.add((EX.Owner, EX.hasPart, outer))
    graph.add((outer, EX.hasPart, middle))
    graph.add((middle, EX.hasPart, inner))
    graph.add((inner, predicate, EX.Target))
    if declared_annotation:
        graph.add((predicate, RDF.type, OWL.AnnotationProperty))

    with patch.object(graph, "subjects", wraps=graph.subjects) as subjects:
        result = get_cross_references(graph, str(EX.Target))

    if expected_context is None:
        assert result.total == 0
        assert result.groups == []
        subjects.assert_not_called()
    else:
        assert result.total == 1
        (group,) = result.groups
        assert group.context == expected_context
        (reference,) = group.references
        assert reference.source_iri == str(EX.Owner)
        assert subjects.call_args_list == [call(None, inner), call(None, middle), call(None, outer)]


def test_subclass_reference() -> None:
    """A subClassOf reference should be found in parent_iris context."""
    g = Graph()
    g.add((EX.Animal, RDF.type, OWL.Class))
    g.add((EX.Dog, RDF.type, OWL.Class))
    g.add((EX.Dog, RDFS.subClassOf, EX.Animal))

    result = get_cross_references(g, str(EX.Animal))
    assert result.total >= 1
    parent_groups = [grp for grp in result.groups if grp.context == "parent_iris"]
    assert len(parent_groups) == 1
    assert parent_groups[0].references[0].source_iri == str(EX.Dog)


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (
            "Wheel",
            {
                "restriction": {"OnlyWheels", "FourWheels"},
                "expression_member": {"WheelOrDoor", "NotWheel"},
            },
        ),
        (
            "hasPart",
            {
                "restriction": {"OnlyWheels", "FourWheels", "HasHorn"},
                "parent_property_iris": {"hasWheel"},
                "expression_member": {"hasDeepPart"},
            },
        ),
        ("horn", {"restriction": {"HasHorn"}, "property_value": {"myCar"}}),
    ],
)
def test_every_use_in_an_axiom_is_reported(target: str, expected: dict[str, set[str]]) -> None:
    """An entity must never look unused while axioms still depend on it."""
    g = Graph()
    g.parse(
        data="""
        @prefix : <http://example.test/car#> .
        @prefix owl: <http://www.w3.org/2002/07/owl#> .
        @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
        :Wheel a owl:Class . :hasPart a owl:ObjectProperty .
        :OnlyWheels rdfs:subClassOf [ owl:onProperty :hasPart ; owl:allValuesFrom :Wheel ] .
        :FourWheels rdfs:subClassOf
            [ owl:onProperty :hasPart ; owl:onClass :Wheel ; owl:qualifiedCardinality 4 ] .
        :WheelOrDoor owl:equivalentClass [ owl:unionOf ( :Door :Wheel ) ] .
        :NotWheel owl:equivalentClass [ owl:complementOf :Wheel ] .
        :HasHorn rdfs:subClassOf [ owl:onProperty :hasPart ; owl:hasValue :horn ] .
        :hasWheel rdfs:subPropertyOf :hasPart .
        :hasDeepPart owl:propertyChainAxiom ( :hasPart :hasWheel ) .
        :myCar :hasPart :horn .
        """,
        format="turtle",
    )

    result = get_cross_references(g, f"http://example.test/car#{target}")

    found = {
        str(group.context): {ref.source_iri.rpartition("#")[2] for ref in group.references}
        for group in result.groups
    }
    assert found == expected
    assert result.total == sum(len(sources) for sources in expected.values())
