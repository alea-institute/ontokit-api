---
title: Settle a Suggestion When Its Pull Request Closes - Plan
type: fix
date: 2026-12-26
artifact_contract: ce-unified-plan/v1
execution: code
---

# Settle a Suggestion When Its Pull Request Closes - Plan

## Goal Capsule

- **Objective:** A suggestion and its pull request always agree on whether the work is still open.
- **Stop conditions:** A need for a migration, or for a change to who may close or reopen a pull request.

## Product Contract

- R1. When a reviewer closes a suggestion's pull request, the suggestion leaves the review queue as dismissed, with one outcome that names the reviewer.
- R2. When the contributor closes it, the suggestion is withdrawn. No reviewer decided it, so no outcome is recorded.
- R3. A close on GitHub has the same effect as a reviewer's close.
- R4. Reopening the pull request brings the suggestion back. It returns to its contributor when a reviewer's feedback is unanswered, and to the review queue otherwise.
- R5. A suggestion that was already decided keeps that decision when its pull request closes.

## Planning Contract

- KTD1. The close and the settlement commit together, under the source branch lock that every other decision takes.
- KTD2. `reviewer_feedback` tells the two restored states apart. A resubmission clears it, so no new column is needed.
- KTD3. Outcomes stay append-only. The database links one outcome to a suggestion, so a reopen detaches the earlier one and keeps its row, as deleting a session already does. A suggestion that is dismissed, reopened, and merged has two rows.

## Implementation Units

- U1. `settle_closed_pull_request` and `restore_reopened_suggestion` in the suggestion service, called from the close and reopen paths.

## Verification Contract

Real PostgreSQL and git: close by owner, contributor, and GitHub, in each unresolved status; reopen, then approve, merge, or revise; and a decided suggestion that stays decided.

## Definition of Done

The local CI script and the full suite pass, and the new tests fail without the fix.
