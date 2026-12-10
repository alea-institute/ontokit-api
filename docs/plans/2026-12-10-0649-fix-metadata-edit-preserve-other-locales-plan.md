---
title: Preserve Ontology Translations During Metadata Edits - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Preserve Ontology Translations During Metadata Edits - Plan

## Goal Capsule

Curators can edit an ontology title or description without losing its other translations. Use the RDF object already selected by the updater (KTD1). The worker delivers focused local commits and test evidence for the orchestrator to integrate.

## Product Contract

### Summary

A metadata edit preserves every RDF value other than the title or description it replaces.

### Problem Frame

Both update paths in `ontokit/services/ontology_extractor.py` remove all objects for the chosen subject and predicate. A title or description in two languages loses one translation when a curator saves an edit.

### Requirements

- R1. Use the updater's existing predicate priority and object selection for both fields.
- R2. Keep the selected literal's language tag on its replacement and preserve the other RDF terms on the predicate.
- R3. Verify title and description edits independently with parsed multilingual Turtle.

## Planning Contract

### Key Technical Decisions

- KTD1. Carry the selected RDF object from detection into the update and remove its exact triple. Keeping the RDF term preserves its identity, including when plain and typed literals share text.
- KTD2. Compare input and output RDF triples as sets to keep the test independent of Turtle serialization order.

## Implementation Units

### U1. Preserve metadata values when replacing the selected term

**Goal** — Satisfy R1–R3 in one fix with regression coverage.

**Files**

- `tests/unit/test_ontology_extractor.py`
- `ontokit/services/ontology_extractor.py`

**Approach** — Start with a failing test using a small inline Turtle fixture, following the existing fixtures in the extractor test module. Apply KTD1 to both update paths after observing the regression.

**Test scenarios**

- Edit only the title in an ontology with English and French titles and descriptions. Verify that its replacement retains the selected language and that the other title and descriptions survive.
- Edit only the description in the same ontology. Verify that its replacement retains the selected language and that the other description and titles survive.

**Verification** — Each test fails against the original update path and passes with the fix.

## Verification Contract

Run the extractor tests and tests that directly import the changed module, serially with the installed environment and offline scout harness. Compare any failures against the assigned branch base. Check formatting and lint on the changed Python files.

## Definition of Done

Both metadata edits preserve the other translations. The focused checks and any upstream integration work are recorded in the worker report.
