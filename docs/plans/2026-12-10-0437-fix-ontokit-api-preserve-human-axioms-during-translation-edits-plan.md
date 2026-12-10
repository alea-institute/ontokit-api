---
title: Preserve human OWL axioms during translation edits - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Preserve human OWL axioms during translation edits - Plan

## Goal Capsule

- Ontology curators retain their OWL annotations when machine translation provenance is edited or removed from the same label.
- KTD1 governs how the translation service identifies its provenance.
- The worker delivers one local implementation commit and the plan. The orchestrator owns full-suite verification and publication.

## Product Contract

### Summary

Read, replace, and remove OntoKit provenance for the exact annotated RDF triple while preserving curator axioms and the base label.

### Problem Frame

The GitHub `dev` blob `471a0b7c1ee2122fa037bd1ba711c809921ed7c7` matches the local base. Its selector accepts every OWL axiom for the triple. Reads stop at the first match and removal deletes all matches, which can hide provenance and erase curator metadata.

### Requirements

- R1. Return machine provenance for the exact subject, property, and literal in either axiom insertion order.
- R2. Reannotation replaces the matching machine provenance. Removal leaves the curator axiom and base label triple intact.
- R3. Support complete provenance blocks whose axiom subjects are blank nodes.

## Planning Contract

### Key Technical Decisions

- KTD1. Match the exact OWL source, property, and target and require the existing `method`, `state`, and `recordDigest` markers. The translation-specific predicates identify the block independently of its node identifier. Validate provenance values during lookup.
- KTD2. Keep the deterministic identifier for ordinary writes. If another resource already uses it as a subject and survives provenance removal, give the new translation axiom a fresh blank node to keep the two blocks separate.

## Implementation Units

### U1. Scope provenance operations to OntoKit axioms

**Goal** Keep curator metadata intact while machine provenance is read and updated.

**Requirements** R1, R2, R3. This unit has no dependencies.

**Files** `ontokit/services/translation_annotations.py` and `tests/unit/test_translation_annotations.py`. The tests exercise graph mutations and Turtle compatibility directly.

**Approach** Apply KTD1 to the shared matcher and KTD2 to annotation writes. Keep the current provenance fields and their RDF encodings.

**Execution note** Add the regression tests and capture their failures against the base implementation before editing the service.

**Test scenarios**

- Look up and remove machine provenance with the curator axiom inserted first and with machine provenance inserted first.
- Reannotate a shared label and verify that only one machine axiom remains with the new metadata.
- Parse a complete blank-node provenance axiom from Turtle, then read and replace it alongside a curator axiom.
- Update a label whose deterministic axiom IRI is already used by a curator and verify that both axiom subjects remain distinct.

**Verification** The focused suite exercises the expected behavior with synthetic graphs and no service dependencies.

## Verification Contract

Run `scout_pytest "$SCOUT_REPOS/ontokit-api/.venv/bin/python" --noconftest tests/unit/test_translation_annotations.py` serially. If the scout helper is unavailable, invoke `python -m pytest` with the same interpreter and worktree imports. Run focused verification before each commit. The orchestrator runs the documented full suite with `pytest tests/ -v --cov=ontokit`.

## Definition of Done

The regression suite reproduces the base defect and passes with the fix. The local commits contain the plan and the focused implementation with its tests. The worker report records results and the remaining orchestrator gate.
