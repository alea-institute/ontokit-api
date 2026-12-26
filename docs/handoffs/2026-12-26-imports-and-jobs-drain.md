# Handoff: imports, large ontologies, and jobs (2026-12-26)

## State

Eleven fixes, one pull request each. All merge cleanly into `dev` at `248433e`, alone and together. Nothing here is merged or deployed.

| Order | Pull request | What it fixes |
|---|---|---|
| 1 | #296 `import-owl-xml` | An OWL/XML file gets a 422 with advice. It used to become an ontology of nonsense. |
| 2 | #297 `import-encodings` | A UTF-16 file, or one with another declared encoding, imports with its text intact. Needs #296. |
| 3 | #298 `import-unwritable` | A file that Turtle cannot hold gets a 422 instead of a 500. |
| 4 | #299 `root-class-query` | The class tree of 120,000 classes opens in 0.07 seconds. It took more than 20. |
| 5 | #300 `index-statistics` | A tree node opens at once after a large import, not after PostgreSQL's own statistics run. Needs #299. |
| 6 | #306 `wide-parent-labels` | A class with more than 32,767 children answers from the index. Needs #300. |
| 7 | #301 `suggestion-base-revision` | Two open tabs on one suggestion can no longer overwrite each other, once the client sends `base_revision`. |
| 8 | #302 `pr-default-target` | A pull request without a target goes to the project's own default branch, not always to `main`. |
| 9 | #303 `github-sweep-isolation` | One project's failed GitHub sync no longer ends the sweep for the projects after it. |
| 10 | #304 `pr-party-sweep-isolation` | The PR Party sweep finishes after one pull request fails. |
| 11 | #307 `git-remote-stall` | A silent GitHub connection no longer stops every job in the worker. |

No migrations, dependencies, or settings change.

## Checked without finding a defect

- **Migrations.** All 60 run up and down on an empty database, and up with rows in every table except `entity_embedding_staging`. Going down with rows works until a migration that refuses on purpose to drop recorded data.
- **Concurrent edits.** Parallel source saves, merges, closes, branch deletions, and branch creations lost no edit and left no half-finished state.
- **Job retries and cancellation.** The index, lint, normalization, consistency, and duplicate jobs were each cancelled at ten different moments and then run again. Every one recorded its failure or finished in time, and every second run gave the full result. The normalization had nothing to change, so a cancel in the middle of its commit is not covered. The embedding and translation jobs were only read.
- **Circular hierarchies.** #263, now on `dev`, visits each class once.

## Known and left alone

- **Large imports are slow.** 60,000 classes (12 MB) take about 40 seconds, because the import parses the file three times. Once #296 to #298 have merged, one parse could serve all three.
- **Large saves are slow too.** A source save of that file takes 21 to 30 seconds.
- **A relative IRI in a file without a base** becomes a `file:///` address.
- **A merge that races the deletion of its project** can answer 500 instead of 404. Nothing is lost.
- **The children of a class come in one answer.** For 50,000 children that is 4.4 MB and about 4 seconds. Pages would change the contract with the web client.
- **Ontologies that an earlier import damaged** stay damaged until someone imports the file again.

## Next step

Review and merge in the order above. Then let the web client send `base_revision` when it saves a suggestion. This public handoff is complete; there is no private companion.
