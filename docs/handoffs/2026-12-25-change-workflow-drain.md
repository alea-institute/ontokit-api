# Change workflow drain, 2026-12-25

This file stands alone. No private companion exists.

## State

One unattended session looked for defects in the change workflow: git storage and branches, pull requests, reviews, suggestions, remote sync, the GitHub integration, and membership. It opened one pull request for each fix against `dev`, from branches named `claude/drain-1224-<topic>`. It merged and deployed nothing.

Later that day, 19 of the 22 were merged. Rows 9, 16, and 19 stay open. A review of those rows, and of the merged fixes, found three defects, and each has its own pull request:

- **Row 18 (`github-ids`):** a review that objects to a suggestion could hang when GitHub's webhook landed first. #193 fixes it.
- **Row 19 (`author-names`):** names made only of quotes or punctuation still could not save. #195 replaces #191.
- **Translation backfill (#160, from another session):** texts that can never be translated blocked the texts behind them. #194 fixes it.

Each pull request has a test that fails on `dev`, plus a full local run on its exact head. A trial merge of all 22 fix branches passed the local checks and the full suite with 5,464 tests.

The table lists all 22 in their merge order.

| Order | Topic | Fix |
|---|---|---|
| 1 | `normalize-current` | Normalization no longer discards edits made since the import |
| 2 | `merge-consistency` | Git and the database agree after a merge |
| 3 | `push-rejection` | A push that the remote refuses counts as a failure |
| 4 | `pr-webhook` | Close webhooks reach the right record and undo no merge |
| 5 | `suggestion-decisions` | A suggestion and its pull request get one decision |
| 6 | `membership-races` | Simultaneous membership changes settle on one result |
| 7 | `sync-status` | A stopped GitHub sync says so and can be restarted |
| 8 | `remote-check-recovery` | A lost remote check no longer blocks the next one |
| 9 | `remote-compare` | A remote check compares the current ontology |
| 10 | `retroactive-prs` | Only real merges become merged pull requests |
| 11 | `mirror-reuse` | A reused branch gets its own GitHub pull request |
| 12 | `pr-diff-base` | A pull request shows only its own changes |
| 13 | `lost-suggestion-branch` | A contributor can go on after losing a branch or token |
| 14 | `sweep-isolation` | One failing suggestion no longer stops the sweep |
| 15 | `branch-routes` | Branch routes agree with their database records |
| 16 | `reopen-branch` | A pull request reopens only while its branches exist |
| 17 | `webhook-setup` | A webhook that an owner adds by hand works |
| 18 | `github-ids` | Reviews keep GitHub IDs above 32 bits |
| 19 | `author-names` | People with unusual display names can save |
| 20 | `broken-head` | A repository recovers when HEAD names a missing branch |
| 21 | `stable-paging` | Lists show each row once across pages |
| 22 | `repo-search` | GitHub receives the whole search text |

`normalize-current` and `auto-embed-current-graph`, from another session, both change the end of `tests/unit/test_source_revision_cas.py`. Keep both additions there, and keep the assertion `storage.downloads == 0`.

## Constraints

- These fixes add no database migration.
- Git holds the current ontology. The copy in object storage dates from the import and serves only projects without a repository.

## Open items

Most valuable first:

1. **Past normalization runs.** Look for commits titled "Normalize ontology to canonical Turtle format" that follow edits. Compare each with its parent, and restore what it removed.
2. **Migration for GitHub IDs.** Columns for hook, review, and comment IDs hold 32 bits. GitHub's IDs exceed that. `github-ids` works around it without a migration.
3. **Migration for one owner.** A partial unique index would enforce one owner for each project.
4. **Storage copy on save.** Source saves write their copy to a key that includes the bucket name twice, so nothing reads it. Before correcting the key, limit the copy to the default branch.
5. **Integration file paths.** Updating a GitHub integration ignores new ontology and Turtle paths. Accepting them needs a check that the file exists.
6. **Automatic GitHub hook.** It subscribes to pushes only, so pull request and review events never arrive.
7. **Integration removal.** Remote sync stays on "webhook" after its integration is gone, so it never runs.
8. **First remote sync save.** Two at once can answer 500.
9. **Short commit hashes.** A missing branch whose name looks like a hash can resolve to an unrelated commit.
10. **Auto-accept during a review.** An objection halts auto-accept once GitHub answers. If the quiet period ends in those seconds, the sweep can still merge the suggestion. A second check of the halt under the branch lock, just before the merge, would close the gap.
11. **Old records.** Merged pull requests recorded in error, and suggestions dismissed while their pull requests stayed open, need an owner's decision.

## Next step

Merge these in order: #193, #194, #188, #190, and #195. Close #191. Then take open item 1.
