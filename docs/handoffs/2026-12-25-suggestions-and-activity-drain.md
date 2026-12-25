# Suggestions, activity, and project settings drain, 2026-12-25

This file stands alone. No private companion exists.

## State

Unattended sessions looked for defects in history and diffs, notifications, analytics, cross-references, project creation, settings, and deletion, the suggestion lifecycle, and the OpenAPI document. They opened one pull request for each fix against `dev`, from branches named `claude/drain-1225-<topic>`. This session merged and deployed nothing.

**First round.** All 27 fixes are on `dev`. Four of them landed in versions that a reviewer corrected: #225, #236, #237, and #243.

**Second round.** Eleven pull requests are open. A reviewer corrected four of them and extended a fifth, and the table holds the versions to merge. Close #245, #248, #251, and #252, which #255, #256, #258, and #259 replace.

| Order | Pull request | Topic | Fix |
|---|---|---|---|
| 1 | #246 | `source-save-loop` | Compare graphs off the event loop when saving source |
| 2 | #247 | `github-merge-resolves` | Resolve a suggestion once its GitHub merge reaches the canonical branch |
| 3 | #256 | `approve-unlanded-once` | Merge the edit when approving a suggestion that only GitHub merged |
| 4 | #250 | `skip-range` | Answer 422 for an oversized `skip` in lint and duplicate lists |
| 5 | #257 | `skip-range-rest` | Do the same for notifications and revisions |
| 6 | #249 | `similar-percent-iris` | Find similar entities whose IRI holds an escape |
| 7 | #255 | `last-run-state` | Tell a branch that was never checked from a clean one |
| 8 | #259 | `quality-commit-and-run` | Say when a stored check no longer matches its branch |
| 9 | #258 | `branch-preference-nul` | Answer 422 for a branch preference over 255 characters |
| 10 | #254 | `index-follows-branch` | Stop serving an index that is behind its branch |
| 11 | #253 | `graph-memory` | Release cached graphs that nobody uses |

Three depend on the one before them in the table: #256 on #247, #257 on #250, and #259 on #255. All eleven merge in this order without a conflict onto `dev` at `90229ee`, and the result passed the local checks and the full suite: 5,733 tests, none skipped. Squash merges can still make the dependent ones conflict; keep the dependent branch's side.

## Constraints

- None of the eleven has a migration. #236, already on `dev`, adds one nullable column, so run `alembic upgrade head` when deploying.
- The suite skips the 6 cases in `tests/integration/test_notification_sockets.py` unless `B12_TEST_DATABASE_URL` and `B12_TEST_REDIS_URL` name disposable services. Set both: these cases caught a fault that a full run had passed.
- The API has no export route, sends no email, and has no revert route. The web client restores a revision by reading it and saving it again.

## Open items

Most valuable first:

1. **Other readers of the index.** Duplicate detection, translation coverage, and AI context read the ontology index without checking that it matches the branch. #254 covers only the ontology read routes.
2. **Ordinary pull requests merged on GitHub.** The canonical repository never receives those edits, because the mirror only sends. #256 repairs this for suggestions only.
3. **Source saves.** With 18,000 classes, garbage collection still froze the server for 0.6 to 1.9 seconds during a save with #246.
4. **Projects without a repository.** `dev` refuses new ones. Existing ones cannot open, and renaming one can save the name and then answer 500.
5. **Stored files of deleted projects.** Deletion now cleans up. Files from earlier deletions remain.
6. **Resubmitted suggestions.** The pull request keeps its first title and description, so its entity list can be out of date. Rewriting it could erase someone's edits, so the owner should choose.
7. **OpenAPI responses.** Ten routes return free-form objects, so generated clients get no types for them.

## Next step

Merge in the table's order, then take open item 1.
