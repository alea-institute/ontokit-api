---
title: Explain a Diverged GitHub Mirror - Plan
type: fix
date: 2026-12-25
artifact_contract: ce-unified-plan/v1
execution: code
---

# Explain a Diverged GitHub Mirror - Plan

## Goal Capsule

- **Objective:** An admin whose mirror says "diverged" sees which of three situations it is, and the one step that settles it.
- **Stop conditions:** A need to import GitHub's commits, or to overwrite GitHub's branch without its owner.

## Product Contract

- R1. While pull requests that GitHub merged still wait here, the answer names them. Merging or approving them here is the next step.
- R2. When nothing is missing here, and only the commits differ, the answer says so and names the commit to reset GitHub's branch to.
- R3. When GitHub has changes that no pull request here explains, the answer warns that a reset removes them.
- R4. The answer is current on every read. It changes as soon as someone merges here, without waiting for the next sync.
- R5. Nothing is imported, and nothing is pushed that was not pushed before.

## Planning Contract

- KTD1. Compute on read, from the last fetched remote branch. No new column and no migration.
- KTD2. "Nothing is missing" means that merging GitHub's branch would leave our files unchanged. This holds for merge commits, squashes, and rebases alike.
- KTD3. The commit to reset to is the merge base. GitHub has it, and our branch contains it, so the next ordinary push succeeds.
- KTD4. `sync_status` stays "diverged". The details go into a new `divergence` field, and `sync_error` says the same in words, so today's client already shows them.

## Implementation Units

- U1. The comparison in the git layer, the explanation, and the response field, in one pull request on top of #262.

## Verification Contract

Real PostgreSQL and git, with a bare repository standing in for GitHub: merge commit and squash, a direct commit on GitHub, a suggestion awaiting approval, and the way out through to a finished sync.

## Definition of Done

The local CI script and the full suite pass, and the new tests fail without the fix.
