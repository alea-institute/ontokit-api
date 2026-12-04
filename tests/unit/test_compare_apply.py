"""Tests for applying accepted compare changes to the base graph."""

from __future__ import annotations

from dataclasses import replace

import pytest
from rdflib import Graph

from ontokit.services.compare_service import (
    ApplyError,
    ChangeValue,
    CompareItem,
    DecisionMark,
    apply_accepted,
    canonical_statements,
    compare_graphs,
)
from tests.unit.test_compare_service import BASE, HEAD, PREFIXES


def _graph(text: str) -> Graph:
    graph = Graph()
    graph.parse(data=text, format="turtle")
    return graph


@pytest.fixture
def graphs() -> tuple[Graph, Graph]:
    head = HEAD.replace(
        "owl:someValuesFrom :Party ] .",
        "owl:allValuesFrom :Party ] .\n:Party rdfs:subClassOf [ owl:unionOf ( :Document :Agreement ) ] .",
    )
    return _graph(BASE), _graph(head)


def _ids(items: list[CompareItem]) -> set[str]:
    return {item.change_id for item in items}


def test_accepting_everything_reproduces_the_head(graphs: tuple[Graph, Graph]) -> None:
    base, head = graphs
    items = compare_graphs(base, head).items
    kinds = {(i.before or i.after).kind for i in items}  # type: ignore[union-attr]
    assert kinds == {"literal", "iri", "blank"}
    result = apply_accepted(base, head, items)
    assert canonical_statements(result) == canonical_statements(head)


def test_accepting_nothing_keeps_the_base(graphs: tuple[Graph, Graph]) -> None:
    base, head = graphs
    assert canonical_statements(apply_accepted(base, head, [])) == canonical_statements(base)


def test_accepting_a_subset_yields_exactly_that_subset(graphs: tuple[Graph, Graph]) -> None:
    base, head = graphs
    items = compare_graphs(base, head).items
    chosen = [
        i
        for i in items
        if i.change_type in {"label_added", "definition_changed", "axiom_added", "edge_removed"}
        or i.change_type == "edge_added"
        and i.after is not None
        and i.after.kind == "blank"
    ]
    assert len({i.change_type for i in chosen}) == 5
    result = apply_accepted(base, head, chosen)
    assert _ids(compare_graphs(base, result).items) == _ids(chosen)


def test_entity_removal_drops_every_statement_and_owned_blank_nodes() -> None:
    base = _graph(
        PREFIXES
        + ':A a owl:Class ; rdfs:label "A"@en ;'
        + " rdfs:subClassOf [ a owl:Restriction ; owl:onProperty :p ; owl:someValuesFrom :B ] .\n"
        + ":B a owl:Class .\n"
    )
    head = _graph(PREFIXES + ":B a owl:Class .\n")
    items = compare_graphs(base, head).items
    (removal,) = [i for i in items if i.change_type == "entity_removed"]
    result = apply_accepted(base, head, [removal])
    assert canonical_statements(result) == canonical_statements(head)


def test_edited_value_replaces_the_proposal(graphs: tuple[Graph, Graph]) -> None:
    base, head = graphs
    items = compare_graphs(base, head).items
    (changed,) = [i for i in items if i.change_type == "definition_changed"]
    edited = replace(
        changed,
        decision=DecisionMark(
            "accepted", edited_value=ChangeValue("literal", "An enforceable agreement.", "en")
        ),
    )
    result = apply_accepted(base, head, [edited])
    (after,) = compare_graphs(base, result).items
    assert after.change_type == "definition_changed"
    assert after.after is not None and after.after.value == "An enforceable agreement."
    assert after.after.language == "en"


def test_missing_head_statement_is_an_error(graphs: tuple[Graph, Graph]) -> None:
    base, head = graphs
    items = compare_graphs(base, head).items
    added = next(i for i in items if i.change_type == "label_added")
    with pytest.raises(ApplyError):
        apply_accepted(base, base, [added])


def test_removal_keeps_blank_nodes_shared_with_surviving_statements() -> None:
    shared = ':B :shape _:shared .\n_:shared :value "kept" .\n'
    base = _graph(PREFIXES + ":A :shape [ :inner _:shared ] .\n" + shared)
    head = _graph(PREFIXES + shared)
    items = compare_graphs(base, head).items
    assert [i.change_type for i in items] == ["edge_removed"]
    result = apply_accepted(base, head, items)
    assert canonical_statements(result) == canonical_statements(head)


CYCLE = (
    PREFIXES
    + '_:a a owl:NamedIndividual ; rdfs:label "A"@en ; :knows _:b .\n'
    + '_:b a owl:NamedIndividual ; rdfs:label "B"@en ; :knows _:a .\n'
)


def test_unanchored_cycle_is_added_and_removed_whole() -> None:
    empty, cycle = _graph(PREFIXES), _graph(CYCLE)
    added = compare_graphs(empty, cycle).items
    assert [i.change_type for i in added] == ["axiom_added", "axiom_added"]
    result = apply_accepted(empty, cycle, added)
    assert canonical_statements(result) == canonical_statements(cycle)
    assert len(result) == len(cycle)

    removed = compare_graphs(cycle, empty).items
    assert canonical_statements(apply_accepted(cycle, empty, removed)) == set()


def test_removing_one_cycle_member_keeps_the_other() -> None:
    cycle = _graph(CYCLE)
    removed = compare_graphs(cycle, _graph(PREFIXES)).items
    first = next(i for i in removed if '"A"@en' in i.before.value)  # type: ignore[union-attr]
    result = apply_accepted(cycle, _graph(PREFIXES), [first])
    labels = {str(o) for o in result.objects(None, None) if str(o) in {"A", "B"}}
    assert labels == {"B"}


def test_head_blank_node_shared_by_two_additions_is_copied_once() -> None:
    shared = ':A :shape _:s .\n:B :shape _:s .\n_:s :value "x" .\n'
    base, head = _graph(PREFIXES), _graph(PREFIXES + shared)
    result = apply_accepted(base, head, compare_graphs(base, head).items)
    assert canonical_statements(result) == canonical_statements(head)
    assert len(result) == len(head)
