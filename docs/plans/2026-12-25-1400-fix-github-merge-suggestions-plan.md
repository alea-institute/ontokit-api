---
title: Suggestions Merged on GitHub - Plan
type: fix
date: 2026-12-25
artifact_contract: ce-unified-plan/v1
execution: code
---

# Suggestions Merged on GitHub - Plan

## Goal Capsule

- **Objective:** A suggestion whose pull request is merged on GitHub ends as accepted once its edit is in the ontology, and never before.
- **Stop conditions:** A need to change which direction the mirror syncs, or to change GitHub review handling.

## Product Contract

- R1. When the canonical target branch contains the suggestion's work, the suggestion becomes `merged`, its outcome is recorded, and its author is told.
- R2. Either event can come first: the pull request webhook or the sync that brings in the commits.
- R3. A project without webhooks resolves the suggestion from the sync alone.
- R4. A merge that GitHub made but the canonical repository lacks leaves the suggestion open. The default outbound-only mirror never imports such a merge.
- R5. Edits saved after GitHub's merge keep the suggestion open.
- R6. Approving a suggestion in the R4 state merges its edit instead of recording an acceptance without one.

## Planning Contract

- KTD1. "Landed" is a question for git: the target contains the source branch head, or it contains GitHub's merge commit and the source head is the one GitHub merged. The second form covers squash and rebase merges.
- KTD2. The webhook stores GitHub's merge commit, head, and merger, so a later sync can answer KTD1.
- KTD3. The decider is `github:<login>`, the form that GitHub reviews already use.
- KTD4. The sync sweep skips pull requests that an OntoKit user merged; their approval records its own outcome.

## Implementation Units

- U1. Webhook, landing check, and sync sweep (R1 to R5).
- U2. Approval of an unlanded merge (R6), as a separate pull request on top of U1.

## Verification Contract

Real PostgreSQL and git, with a bare repository standing in for GitHub: merge commit, squash, both event orders, no webhook, outbound-only, and later edits.

## Definition of Done

Both units pass the local CI script and the full suite, and their tests fail without the fix.
