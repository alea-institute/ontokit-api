# Handoff: imports, large ontologies, and jobs (2026-12-26)

## State

Eleven fixes, one pull request each. Nothing here is merged or deployed. Two reviews replaced three of the first versions: #305 replaces #298, #309 replaces #307, and #312 replaces both #306 and #308. Close the replaced ones without merging.

In the order below, all merge cleanly into `dev` at `248433e` with merge commits. With squash merges, #297 and then #305 conflict in `ontokit/services/ontology_extractor.py`, and #312 conflicts in `ontokit/services/ontology_index.py`, because `dev` already holds the earlier half of each. Take the pull request's side of the conflicting hunks (`git merge --squash -X theirs`), not its whole file.

| Order | Pull request | What it fixes |
|---|---|---|
| 1 | #296 `import-owl-xml` | An OWL/XML file gets a 422 with advice. It used to become an ontology of nonsense. |
| 2 | #297 `import-encodings` | A UTF-16 file, or one with another declared encoding, imports with its text intact. Needs #296. |
| 3 | #305 `import-unwritable-encodings` | A file that Turtle cannot hold gets a 422 instead of a 500. A Turtle file with a byte order mark stays readable. Needs #297. |
| 4 | #299 `root-class-query` | The class tree of 120,000 classes opens in 0.07 seconds. It took more than 20. |
| 5 | #300 `index-statistics` | A tree node opens at once after a large import, not after PostgreSQL's own statistics run. Needs #299. |
| 6 | #312 `wide-parent-count-lookup` | A class with more than 32,767 children answers from the index, in about 4 seconds, and as fast on every later request. Needs #300. |
| 7 | #301 `suggestion-base-revision` | Two open tabs on one suggestion can no longer overwrite each other, once the client sends `base_revision`. |
| 8 | #302 `pr-default-target` | A pull request without a target goes to the project's own default branch, not always to `main`. |
| 9 | #303 `github-sweep-isolation` | One project's failed GitHub sync no longer ends the sweep for the projects after it. |
| 10 | #304 `pr-party-sweep-isolation` | The PR Party sweep finishes after one pull request fails. |
| 11 | #309 `git-remote-stall-overlap` | A silent GitHub connection no longer stops every job in the worker. One project still syncs once at a time. |

No migrations, dependencies, or settings change.

## Checked without finding a defect

- **Migrations.** All 60 run up and down on an empty database, and up with rows in every table except `entity_embedding_staging`. Going down with rows works until a migration that refuses on purpose to drop recorded data.
- **Concurrent edits.** Parallel source saves, merges, closes, branch deletions, and branch creations lost no edit and left no half-finished state.
- **Job retries and cancellation.** The index, lint, normalization, consistency, and duplicate jobs were each cancelled at ten different moments and then run again. Every one recorded its failure or finished in time, and every second run gave the full result. The normalization had nothing to change, so a cancel in the middle of its commit is not covered. The embedding and translation jobs were only read.
- **Circular hierarchies.** #263, now on `dev`, visits each class once.
- **Syncs that overlap, fail, or stop.** With #309, 480 rounds of four syncs of one project, with saves in between and with failures and cancellations in most, never ran two transfers at once and lost no commit. A worker process killed during a sync, 40 times, left nothing that stopped the next one.

## Known and left alone

- **A mirror whose transfer outlasts the worker's job limit holds up the sweep.** Later sweeps wait for that transfer, and the projects after it wait too, until it ends or stays silent for two minutes.
- **Large imports are slow.** 60,000 classes (12 MB) take about 40 seconds, because the import parses the file three times. Once #296, #297, and #305 have merged, one parse could serve all three.
- **Large saves are slow too.** A source save of that file takes 21 to 30 seconds.
- **A relative IRI in a file without a base** becomes a `file:///` address.
- **A merge that races the deletion of its project** can answer 500 instead of 404. Nothing is lost.
- **The children of a class come in one answer.** For 50,000 children that is 4.4 MB, and building it takes most of the request. Pages would change the contract with the web client.
- **Ontologies that an earlier import damaged** stay damaged until someone imports the file again.

## Next step

Review and merge in the order above. Then let the web client send `base_revision` when it saves a suggestion. This public handoff is complete; there is no private companion.
