---
title: Handle damaged quality job status - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Handle damaged quality job status - Plan

## Goal Capsule

Clients polling either quality job endpoint receive a usable error when a cached failure status is damaged. The worker delivers one local change for the orchestrator to verify and publish in a single PR.

## Product Contract

### Summary

Use the existing generic job failure response when the API cannot read an error message from the cached status.

### Problem Frame

Both handlers on `origin/dev` at `6ffbe2fd` decode status bytes outside their exception handler and call `.get()` on any parsed JSON value. Invalid UTF-8 and valid JSON scalars or arrays can raise before FastAPI builds the expected error response.

### Requirements

- R1. A damaged status returns HTTP 500 with `Job failed: Unknown error` from both job endpoints.
- R2. A valid failure object returns HTTP 500 with its original error message.
- R3. Preserve HTTP 202 for pending jobs, HTTP 200 for completed jobs, and HTTP 404 for missing jobs.

## Planning Contract

### Key Technical Decisions

- KTD1. Share the status handling in `ontokit/api/routes/quality.py` so both routes decode UTF-8 and validate the JSON shape the same way. Use the existing pending response and return the cached error only when it is a string in a JSON object. Both worker tasks write string errors in `ontokit/worker.py`. Covers R1–R3.

## Implementation Units

### U1. Cover and fix cached status handling

**Files** `tests/unit/test_quality_job_status.py` and `ontokit/api/routes/quality.py`.

**Execution note** Add the direct-handler tests first. Mock project access and Redis, then run them against the base handlers before applying KTD1.

**Test scenarios**

- For both routes, assert the exact 500 detail for a JSON scalar, JSON list, invalid UTF-8, and an object with a non-string error. Include malformed JSON and a valid failure message to pin the existing behavior.
- Use the existing status cases in `tests/unit/test_quality_routes.py` to verify cached results, pending response bodies, and missing jobs.

## Verification Contract

Run `scout_py "$REPOS/ontokit-api/.venv/bin/python" --noconftest tests/unit/test_quality_job_status.py` or its direct pytest equivalent if the helper is unavailable. Run `TestGetQualityJobResult` and `TestGetDuplicateJobResult` from `tests/unit/test_quality_routes.py` separately with conftest enabled. Use the main checkout's interpreter read-only with this worktree on `PYTHONPATH`. Run the focused tests serially and use `-o addopts=` to disable default coverage in direct pytest runs. The orchestrator runs the full suite with `pytest tests/ -v --cov=ontokit`.

## Definition of Done

The damaged-shape and invalid-encoding regressions fail on the base and pass with the fix. The malformed JSON and valid failure controls pass in both runs. Commit the plan, targeted tests, and route change. Record the results and full-suite handoff in the untracked worker report.
