---
title: Skip Blank Ontology Metadata - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Skip Blank Ontology Metadata - Plan

## Goal Capsule

Make ontology titles and descriptions fall back when a metadata value contains only whitespace. Deliver the plan and one focused implementation in local commits for orchestrator review.

## Product Contract

The extractor currently accepts the first nonempty string in each metadata search. Spaces and tabs therefore mask usable metadata further down the search.

### Requirements

- R1. Skip empty and whitespace-only values when extracting titles and descriptions.
- R2. Preserve subject and property priority and return the original string of the first usable value.
- R3. Return `None` for a field when the search finds no usable value.

## Planning Contract

- KTD1. Use the stripped string to decide whether a candidate is usable and return the original string. Apply the check in both the ontology IRI search and the fallback across `owl:Ontology` subjects.

## Implementation Units

### U1. Fall back from blank metadata

- **Goal** Apply R1–R3 through `OntologyMetadataExtractor.extract_metadata()`.
- **Dependencies** None.
- **Files** `ontokit/services/ontology_extractor.py` and `tests/unit/test_ontology_extractor.py`.
- **Approach** Apply KTD1 inside the existing loops. The current property order is Dublin Core, Dublin Core Terms, then RDFS.
- **Execution note** Add inline Turtle regressions and observe them fail against the base extractor before changing it.
- **Test scenarios**
  - For named and anonymous ontology subjects, blank Dublin Core values fall through to usable Dublin Core Terms values ahead of usable RDFS values. The returned strings keep their surrounding spaces.
  - For named and anonymous ontology subjects with only blank metadata, the title and description are both `None`.

## Verification Contract

Run `scout_py "$REPOS/ontokit-api/.venv/bin/python" tests/unit/test_ontology_extractor.py -k extract` and the direct consumer tests in `tests/unit/test_project_service.py` serially before committing. Compare any unexpected failure to the base.

## Definition of Done

The new tests reproduce the bug on the base and pass with the fix. The worker report records the focused results and any remaining host verification.
