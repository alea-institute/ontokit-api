---
title: Stabilize embedding text across RDF insertion orders
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Stabilize embedding text across RDF insertion orders

## Goal Capsule

Equivalent RDF graphs produce byte-identical embedding input when their triples are inserted in different orders. The worker delivers focused local commits and verification evidence. The orchestrator owns review and delivery to `alea-institute/ontokit-api:dev`.

## Product Contract

### Summary

Use a consistent order for labels, descriptions, named parents, and aliases in class and property embedding text.

### Problem Frame

The builder on `origin/dev` uses RDF graph iteration order both to choose text and to render lists. Reloading the same triples can switch a primary label with an alias or change the description sent for embedding.

### Requirements

- R1. Reversing insertion order yields identical UTF-8 output for both an OWL class and a property.
- R2. Literal comments take precedence over literal definitions. Choose consistently among multiple values of the applicable predicate.
- R3. Preserve the parent predicate for each entity type, the named-parent filter, local-name fallbacks, and the membership of alternative labels.

## Planning Contract

### Key Technical Decisions

- KTD1. Compare the rendered strings lexically with Python's default string order. Choose the minimum text for primary labels, descriptions, and parent labels. Literals with identical rendered text tie harmlessly because language and datatype metadata are absent from the output.
- KTD2. Sort parent display strings and the combined alternative labels. Keep entries for distinct parents with identical display strings and preserve existing alias multiplicity.

## Implementation Units

### U1. Stabilize the embedding text builder

**Goal and requirements** Cover R1–R3 at the builder's graph-to-text interface.

**Files** Update `ontokit/services/embedding_text_builder.py` and `tests/unit/test_embedding_text_builder.py`.

**Approach** Add the permutation regressions first and demonstrate their failure on the base builder. Apply KTD1 and KTD2 at the existing selection and formatting points.

**Test scenarios**

- A class has several labels, comments, definitions, aliases, and named parents. Give one parent several labels and use an unlabeled parent to exercise the local-name fallback. Assert byte equality and expected text, including comment precedence and filtering of anonymous parents and `owl:Thing`.
- A property has several labels, several definitions, aliases, and several superproperties. Give one parent several labels and include a subclass triple to prove the property uses `rdfs:subPropertyOf`. Assert byte equality and expected text, including deterministic definition fallback.

**Verification** The two regressions pass along with the existing builder tests.

## Verification Contract

Run the embedding tests serially using the main checkout's read-only Python environment and this worktree on `PYTHONPATH`. Compare unexpected failures against the base. Run Ruff on the changed Python files. The worker contract assigns the full suite to CI.

## Definition of Done

The regressions prove order independence and the expected content. The diff contains the plan, focused tests, and builder change. Record exact verification commands and results in the untracked worker report.
