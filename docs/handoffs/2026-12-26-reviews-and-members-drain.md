# Handoff: reviews, members, and the GitHub mirror (2026-12-26)

## State

Seven fixes, one pull request each, based on `dev` at `753085d`. Nothing is merged or deployed. They follow the ten in #269.

| Order | Pull request | What it fixes |
|---|---|---|
| 1 | #285 `approval-one-notice` | An approval sends its contributor one notification instead of two. |
| 2 | #286 `jobs-after-deletion` | Index and embedding jobs end quietly when their branch or project was deleted. Real failures stay loud. |
| 3 | #287 `closed-suggestion` | Closing a suggestion's pull request settles the suggestion, and reopening brings it back. |
| 4 | #288 `merged-branch-cleanup` | A merge into any branch deletes its source branch when asked. It worked only for the default branch. |
| 5 | #289 `join-request-added` | Adding someone directly answers their join request, so it cannot bring them back after they leave. |
| 6 | #290 `mirror-missing-branch` | A mirror that points at a branch this project lacks reports an error instead of "idle". |
| 7 | #284 `mirror-state` | A diverged mirror says why, and what its admin can do. Needs #261, and then #262 or its replacement, #280. |

No migrations, dependencies, or settings change.

## Life cycles walked

Real PostgreSQL, Redis, git, and HTTP routes. Object storage was a stand-in.

- **A member** asks to join, is approved or added directly, changes role between suggester, editor, and viewer, and leaves with an active suggestion, a submitted one, one that waits for changes, and an open pull request. Others can finish or close all of it. Ownership transfers, and the former owner leaves.
- **A project** is renamed, or its repository's default branch moves, during a review. Six renames raced an approval or the removal of the suggestion's author. No edit, name, or description was lost.
- **Two reviewers** act at the same moment: all 45 pairs of approve, reject, request changes, dismiss, bulk accept, merge, close, object, and approve the pull request. Each pair ended with one decision, at most one outcome, and at most one merge.

## Constraints

- **A pull request keeps its target.** After the default branch moves, a suggestion submitted earlier still merges into the branch that its pull request names. Only new submissions use the new default.
- **No route changes the repository's default branch.** The GitHub settings choose only which branch is mirrored.
- **Outcomes are append-only.** A suggestion that is dismissed, reopened, and merged has two rows. The first no longer links to it.
- **A reviewer who asked for changes cannot reject or dismiss before the contributor answers.** An admin can close the pull request instead, which now settles the suggestion.

## Known and left alone

- Suggestions stranded before #287 stay so. An admin settles one by reopening and closing its pull request again.
- Source branches kept before #288 stay. The branch list offers a delete.
- Stored notifications keep the project name they were sent with.

## Next step

Review and merge in the order above. This public handoff is complete; there is no private companion.
