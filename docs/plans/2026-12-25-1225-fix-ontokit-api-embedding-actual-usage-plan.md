---
title: Charge embedding budgets for billed tokens
type: fix
date: 2026-12-25
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Charge embedding budgets for billed tokens

## Goal Capsule

A paid embedding call reserves an estimated cost, one token per four characters, and never corrects it. Text in dense scripts costs several times the estimate, so a project can spend past its cap unnoticed. Record the tokens the provider billed as soon as it reports them.

## Product Contract

- R1. After a successful paid call, the audit row holds the billed input tokens and their cost. The next budget check counts them.
- R2. When a provider reports no usable count, the estimate stays. A missing count never lowers recorded spend.
- R3. A failed or interrupted call keeps its reserved estimate, as today.

## Planning Contract

- KTD1. Providers report usage through a context variable that the budget code opens around the call. Return types stay as they are, so callers and test doubles keep working, and concurrent calls stay apart.
- KTD2. One call may take several requests. Use the sum only when every request reported a count.
- KTD3. `finalize_llm_call` already accepts billed usage for text generation. Reuse it; no schema or migration change.

## Implementation Units

### U1. Specify the regression

Add `tests/integration/test_embedding_actual_usage.py` with a fake HTTP transport and real PostgreSQL: both providers, several requests in one call, and responses without usage.

### U2. Report and record usage

Add `ontokit/services/embedding_providers/usage.py`. Report from the OpenAI and Voyage providers. Collect in `ontokit/services/embedding_service.py` and pass the result to the finalizer.

## Verification Contract

The new tests fail before U2 and pass after it. Run the repository's local CI script and the full suite in shards, and compare failures against the base branch.

## Definition of Done

One pull request, stacked on the embedding branch that changes the same service file, records the evidence and decisions.
