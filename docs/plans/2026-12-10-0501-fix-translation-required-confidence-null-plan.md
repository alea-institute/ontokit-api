---
title: Reject null required translation confidence - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Reject null required translation confidence

## Goal Capsule

- API callers receive a typed `invalid_response` result when a provider returns null for required confidence.
- The parser applies the existing numeric validator to required confidence (KTD1).
- The worker delivers locally verified commits. The orchestrator owns full-suite verification and publication.

## Product Contract

### Summary

Confidence-mode translation requires a numeric provider score from 0 to 1.

### Problem Frame

The parser at local `origin/dev` (`6ffbe2fd`) accepts a present but null confidence field. The service then raises an assertion outside the parser's `ValueError` handler.

### Requirements

- R1. Required confidence rejects null, missing, and invalid scores and accepts zero.
- R2. Optional confidence preserves the two-element tuple and its `None` score when the field is absent or null.
- R3. A null score in confidence mode returns `invalid_response` before the back-translation provider call.

## Planning Contract

### Key Technical Decisions

- KTD1. Send required confidence through the existing numeric validator, including a null value. The service already maps parser validation errors to `invalid_response`.

## Implementation Units

### U1. Validate required confidence at the parser boundary

**Goal** Return the typed error on malformed confidence-mode responses.

**Requirements** R1, R2, R3.

**Files** `ontokit/services/llm/prompts/translation.py` and `tests/unit/test_translation_service.py`.

**Approach** Apply KTD1 and preserve the optional-confidence path used by consensus and back-translation.

**Execution note** Add and run the regression cases against the base implementation before editing the parser.

**Test scenarios**

- Parse synthetic responses with null or missing confidence and an invalid string score in required mode. Each raises `ValueError`.
- Parse a required zero score and verify the translation and zero score in the returned tuple.
- Parse optional null and missing scores and verify the translation and `None` in the returned tuple.
- Run confidence-mode translation with a fake provider returning null and verify the typed error and zero verifier calls.

**Verification** Run the focused translation-service tests with the main checkout's installed Python environment and worktree imports.

## Verification Contract

Run the focused file serially before committing. Compare unexpected focused failures against the base. The orchestrator runs the full documented suite.

## Definition of Done

The new tests expose both null regressions on the base and pass with the fix. The worktree has one plan, scoped commits, and an untracked worker report. Remove any temporary files created in the worktree during verification.
