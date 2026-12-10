---
title: Skip irrelevant blank-node walks in cross-references - Plan
type: fix
date: 2026-12-10
product_contract_source: ce-plan-bootstrap
---

# Skip irrelevant blank-node walks in cross-references - Plan

## Goal Capsule

Reduce work in cross-reference lookups while preserving which named entities the API returns and how it groups them. Use predicate classification before owner resolution (KTD1). Deliver one local change with the plan and regression tests for orchestrator review.

## Product Contract

### Summary

Skip owner walks for incoming triples that cannot produce a cross-reference.

### Problem Frame

On `origin/dev` at `e10c773b`, `get_cross_references` traces a blank-node subject back to named owners before it checks whether the incoming predicate qualifies. A discarded reference can therefore still traverse an entire chain of blank nodes.

### Requirements

- R1. Skip owner traversal for incoming predicates outside the existing context map and without an explicit `owl:AnnotationProperty` declaration.
- R2. Preserve mapped contexts, their precedence over annotation declarations, and the `annotation_value` fallback. Qualifying blank-node references still resolve to named owners.
- R3. Prove traversal and attribution with synthetic, instrumented regression tests.

## Planning Contract

### Key Technical Decisions

- KTD1. Move the existing predicate classification ahead of subject resolution so its predicate rules, RDFLib lookups, and response assembly can be reused directly. Governs R1 and R2.

## Implementation Units

### U1. Filter incoming predicates before resolving owners

Covers R1–R3. Work in `tests/unit/test_cross_reference.py` and `ontokit/services/cross_reference_service.py`.

Add the tests first. Instrument the RDFLib lookups used by owner resolution on a chain of three blank nodes rooted at a named class. Verify that an undeclared predicate produces an empty response and zero owner lookups. Verify that a mapped structural predicate and a declared annotation property each traverse the chain and produce exactly one reference to the named class in the expected context. Declare the mapped predicate as an annotation property in its case to exercise precedence. Observe the ignored case fail before moving the existing classification block.

## Verification Contract

Run the focused cross-reference tests and the documented full pytest suite using the installed interpreter from the main checkout with this worktree on the import path. Compare failures against the unmodified branch base. Run available local checks on the final change and record commands, counts, and exit codes.

## Definition of Done

- The new regression reproduces the unnecessary walk on the base and all focused cases pass with the implementation.
- The lightweight plan and tested change are committed locally with scoped paths. The untracked worker report records verification results and follow-up gates.
