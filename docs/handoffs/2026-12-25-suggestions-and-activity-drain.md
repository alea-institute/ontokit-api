# Suggestions, activity, and project settings drain, 2026-12-25

This file stands alone. No private companion exists.

## State

One unattended session looked for defects in history and diffs, notifications, analytics, cross-references, project creation, settings, and deletion, the suggestion lifecycle, and the OpenAPI document. It opened one pull request for each fix against `dev`, from branches named `claude/drain-1225-<topic>`. Other sessions use the same prefix, so go by number. It merged and deployed nothing.

Another session reviewed this work and corrected three of its pull requests. The corrected versions hold the original commits, so close #210, #226, and #230 and merge #225, #236, and #237 instead. The table already does.

Each pull request has a test that fails on `dev`, plus a full local run on its exact head. The three corrected versions ran the full suite only as part of combined trees. A trial merge of all 27 passed the local checks and the full suite with 5,629 tests.

The table lists them in merge order.

| Order | Pull request | Topic | Fix |
|---|---|---|---|
| 1 | #225 | `graph-reload-gap` | Readers no longer get an old ontology from memory |
| 2 | #211 | `cross-reference-path` | Cross-references read the right ontology file |
| 3 | #221 | `cross-reference-contexts` | Report every use of an entity in cross-references |
| 4 | #219 | `percent-iris` | Find entities whose IRI holds an escape |
| 5 | #212 | `suggestion-without-pr` | A suggestion that lost its pull request can be decided or resubmitted |
| 6 | #238 | `approve-objection` | Let an objection stop an approval in progress |
| 7 | #239 | `pr-page-merge` | Resolve a suggestion merged from its pull request page |
| 8 | #229 | `my-suggestions-query` | List a contributor's suggestions in two queries |
| 9 | #228 | `auto-resubmit-note` | Keep system text out of the contributor's note |
| 10 | #227 | `rename-keeps-edits` | Stop a rename from committing the import copy |
| 11 | #236 | `ontology-path-everywhere` | Keep track of the ontology file when a connection changes |
| 12 | #213 | `project-list-survives` | Keep one unusual import from hiding every project |
| 13 | #215 | `import-long-metadata` | Import ontologies with long titles |
| 14 | #217 | `project-deletion` | Delete a project's stored files with it |
| 15 | #218 | `project-delete-conflicts` | Answer deletion conflicts with 404 or 409 |
| 16 | #216 | `revision-history` | Page the whole revision history in one walk |
| 17 | #237 | `commits-between-exact` | Stop a branch commit list at its fork point |
| 18 | #231 | `diff-renames` | Report renames and exact line counts in diffs |
| 19 | #214 | `nul-text` | Answer 422 for text that holds a NUL character |
| 20 | #234 | `number-range` | Answer 422 for numbers the database cannot hold |
| 21 | #235 | `commit-identity-null` | Accept null for the commit identity choice |
| 22 | #220 | `notification-paging` | Let clients reach every notification |
| 23 | #232 | `activity-counts` | Give each person, entity, and day one count |
| 24 | #233 | `activity-default-branch` | Count activity on the default branch only |
| 25 | #240 | `openapi-tags` | Describe the route groups that exist |
| 26 | #241 | `parse-off-loop` | Parse ontologies off the event loop when saving |
| 27 | #242 | `import-git-failure` | Refuse a new project that gets no repository |

Four pull requests build on another, and must follow it: `cross-reference-path` on `graph-reload-gap`, `project-delete-conflicts` on `project-deletion`, `activity-default-branch` on `activity-counts`, and `pr-page-merge` on `approve-objection`.

Three merges conflict, and in each the answer is to keep both sides:

- `project-delete-conflicts` and `import-long-metadata` add constants at the same place in `ontokit/services/project_service.py`.
- `cross-reference-path` and `graph-reload-gap` add imports and tests at the same places in `tests/integration/test_graph_cache_freshness.py`. Keep both tests whole.
- `number-range` and `graph-reload-gap` add an import at the same place in `ontokit/api/routes/projects.py`.

## Constraints

- `ontology-path-everywhere` adds one nullable column. Run `alembic upgrade head` when deploying it. No other fix has a migration.
- Three pull requests change an existing test that required the fault: `suggestion-without-pr`, `rename-keeps-edits`, and `import-git-failure`. Each body names the test and asks for a review.
- The API has no export route, sends no email, and has no revert route. The web client restores a revision by reading it and saving it again.

## Open items

Most valuable first:

1. **Source saves.** A direct save parses the ontology on the event loop. With 18,000 classes, it froze the process for about 6.6 seconds on `dev`, and for about 3.3 with every fix here merged.
2. **Projects without a repository.** `import-git-failure` stops new ones. Existing ones cannot open, and renaming one can save the name and then answer 500.
3. **Merges made on GitHub.** The webhook does not resolve the linked suggestion. `finish_merged_suggestion`, from `pr-page-merge`, can do it.
4. **Stored files of deleted projects.** `project-deletion` cleans up from now on. Files from earlier deletions remain.
5. **Resubmitted suggestions.** The pull request keeps its first title and description, so its entity list can be out of date. Rewriting it could erase someone's edits, so the owner should choose.
6. **Lint and duplicate lists.** Their `skip` values have no upper limit, so a huge one answers 500.
7. **Branch preference.** A name over 255 characters answers 500.
8. **Semantic search.** One route decodes an entity's IRI twice, the fault that `percent-iris` fixes elsewhere.
9. **OpenAPI responses.** Ten routes return free-form objects, so generated clients get no types for them.

## Next step

Merge in the table's order, then take open item 1.
