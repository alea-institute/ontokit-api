# Handoff: index readers, GitHub merges, and the project life cycle (2026-12-25)

## State

Nine fixes, one pull request each, all based on `dev` at `753085d`. Together they merge without conflict, and that tree passes the local checks and the full suite with socket tests: 5,763 passed, 0 skipped. Nothing is merged or deployed.

| Order | Pull request | What it fixes |
|---|---|---|
| 1 | #263 `ancestor-query` | Opening a class visits each ancestor once. 40 classes in 19 levels: 6.5 s down to 0.03 s. |
| 2 | #261 `late-reopen` | A late "reopened" event leaves a merged pull request merged. |
| 3 | #262 `github-merge-pending` | A pull request that only GitHub merged stays open here, says so, and can be merged here once. Needs #261. |
| 4 | #260 `index-readers` | AI context, validation, translation coverage, and duplicate detection never use an index that is behind its branch. |
| 5 | #265 `cycle-all-parents` | Validation finds a circle through any parent. Needs #263 and #260. |
| 6 | #266 `validate-default-branch` | Validation and generation use the project's own default branch. Needs #260. |
| 7 | #264 `history-order` | A commit recorded late takes its place before the saves that follow it. |
| 8 | #268 `source-save-stall` | A repeat save parses once: about 2.4 s less at 18,000 classes. |
| 9 | #267 `suggest-without-ontology` | Suggesting on a project without an ontology answers 400, not 500. |

No migrations, dependencies, or settings change.

## Life cycle walked

Real PostgreSQL, Redis, git, HTTP routes, and worker jobs in their own process. Object storage was a stand-in. Covered: create, import (Turtle and RDF/XML), edit, branch, pull request, review, merge, suggest, request changes, resubmit, approve, reject, discard, conflict, bulk review, anonymous suggestion, rename, reading the file back, and delete. Also races: three saves, four session starts, three submits, approve against reject, double merges, and delete against save. Each race had one winner and no lost edit.

## Constraints

- **Garbage collection.** Every long pause during a save is a full collection, set off by RDFLib's allocations while it parses. One parse per save remains, with a pause of 0.4 to 0.6 s at 18,000 classes. Removing it needs a process-wide collector setting, which is an operator's choice.
- **GitHub merges.** An outbound-only mirror still reports "diverged" after someone merges on GitHub. Commits added only on GitHub never arrive here.
- **Histories recorded out of order before the fix stay so.** Repairing them means rewriting stored times.

## Known and left alone

- Index and embedding jobs fail loudly when their branch or project was deleted first. The failures are harmless but fill the log. Other work covers those jobs.
- A source save stores its extra copy under a second object key, which nothing reads. Git holds the ontology, and deletion removes both keys.
- One approval sends the contributor two notifications: "merged" and "approved".
- `target_branch` of a new pull request still defaults to `main`. On other projects the route refuses clearly.

## Next step

Review and merge in the order above. This public handoff is complete; there is no private companion.
