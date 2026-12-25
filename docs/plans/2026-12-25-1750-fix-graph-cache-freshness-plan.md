---
title: Make ontology reads follow the branch head
type: fix
date: 2026-12-25
artifact_contract: ce-unified-plan/v1
execution: code
---

# Make ontology reads follow the branch head

## Goal Capsule

`OntologyService` keeps one parsed graph for each project and branch. Only the source editor clears it. Merges, suggestion saves, settings changes, remote sync, and worker jobs move the branch in git but leave the old graph in memory, so the class tree, class graph, and cross-references show old content until the process restarts. Tie each cached graph to the commit it came from.

## Product Contract

- R1. A tree, class, graph, or cross-reference read shows the branch's current commit, whichever process or route wrote it.
- R2. A deleted branch stops answering from its old graph. A new branch that reuses the name shows its own content.
- R3. Simultaneous readers of an unchanged branch cause one parse, and a parse does not stall other requests.

## Planning Contract

- KTD1. Record the branch head next to each cached graph and compare it on every read. Clearing the cache in each writer would miss other processes and any writer added later.
- KTD2. Read the head before the file. A commit that lands in between leaves an older recorded head, so the next reader loads again.
- KTD3. Project routes and cross-references share one cache, so they share one lock and one freshness check.

## Implementation Units

### U1. Prove the defect

`tests/integration/test_graph_cache_freshness.py` drives the real routes with PostgreSQL and bare repositories.

### U2. Track revisions

`ontokit/services/ontology.py` records revisions and parses in a thread. `ontokit/api/dependencies.py` holds the shared lock and check. `ontokit/api/routes/projects.py` uses both.

## Verification Contract

Run the new tests against `dev` and the fix, then `scripts/ci-local.sh` and the full suite on the exact head.

## Definition of Done

One pull request against `dev` with the failing-test proof and full local results.
