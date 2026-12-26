---
title: "fix: Keep two open tabs from overwriting one suggestion"
date: 2026-12-26
type: fix
---

# fix: Keep two open tabs from overwriting one suggestion

## Problem

A contributor has one active session per project, so two open tabs save to the same branch. Each save carries the whole file. The second tab's save therefore removes the first tab's edit, and nobody hears about it. Closing an old tab does the same through its final flush.

The source editor already guards against this with `base_revision`.

## Change

1. **Schema:** `SuggestionSaveRequest` and `SuggestionBeaconRequest` accept an optional `base_revision`, a full commit hash.
2. **Service:** under the branch's write lock, a save whose base is not the branch head answers 409 with the source editor's conflict body. A flush is dropped, since nobody waits for its answer.
3. **Routes:** both save routes describe the 409.

A client that sends no base saves as before.

## Proof

`tests/integration/test_suggestion_base_revision.py`, on PostgreSQL and git: two tabs, an old tab closing, an anonymous session, and a client without a base.

## Out of scope

Merging the two edits. The client knows both texts and can show them.
