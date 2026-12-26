---
title: Ordinary Pull Requests Merged on GitHub - Plan
type: fix
date: 2026-12-25
artifact_contract: ce-unified-plan/v1
execution: code
---

# Ordinary Pull Requests Merged on GitHub - Plan

## Goal Capsule

- **Objective:** A pull request reads as merged only when its edit is in the ontology. One that only GitHub merged stays available to merge here.
- **Stop conditions:** A need to import GitHub's commits into an outbound-only project. That would let a merge on GitHub bypass review.

## Product Contract

- R1. When GitHub merges a pull request whose work the canonical repository lacks, the pull request keeps its local status, and its answer says `merged_on_github`.
- R2. An owner or admin can then merge it here, under the usual approval rules. It is merged once.
- R3. When a sync brings the work in, the pull request becomes merged without help.
- R4. A pull request recorded as merged before this fix, though its work never came, can be reopened by its author or an admin.
- R5. Suggestions keep the behavior of the plan `2026-12-25-1400-fix-github-merge-suggestions-plan.md`.

## Planning Contract

- KTD1. "Landed" is that plan's KTD1: git answers it.
- KTD2. A GitHub actor in `merged_by` on a pull request that is not merged is the marker. No new column.
- KTD3. A mirror that GitHub already merged receives title and description changes only.
- KTD4. Nothing reopens old records automatically. A squash merge without a stored commit cannot be told from a missing one.

## Implementation Units

- U1. Webhook, sync sweep, reopening, mirror, and the response field, in one pull request.

## Verification Contract

Real PostgreSQL and git through the service: merge commit and squash, both mirror directions, approvals, a pull request closed here, repeated events, and an old record.

## Definition of Done

The local CI script and the full suite pass, and the new tests fail without the fix.
