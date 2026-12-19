# Drain status, 18 December 2026

On 18 December 2026, a cloud drain session opened ten pull requests against `dev`: two test-isolation fixes, seven input-hardening fixes, and one formatting pass. It merged nothing and deployed nothing. It held one more finding back for private handling under `SECURITY.md`.

## What opened

| PR | Branch (`claude/drain-1218-…`) | What it does |
| --- | --- | --- |
| #132 | `review-test-db-isolation` | The GET review lookup test opened a real PostgreSQL session through the reader-privacy dependency. It now uses the mocked session. |
| #133 | `validation-nonfinite-422` | A body carrying bare `NaN` or `Infinity` that failed validation answered 500, because FastAPI's 422 echoed the value and JSON refused it. It now answers 422 on every route. |
| #134 | `llm-config-bounds` | LLM and embedding config updates take column-length strings, `model_tier` of `quality` or `cheap`, and finite, non-negative budgets. A `NaN` budget used to disable the cap silently. |
| #135 | `project-input-bounds` | `label_preferences` must fit its `String(2000)` column as JSON; member `user_id` runs 1 to 255 characters. |
| #136 | `bound-bulk-lists` | Rank-suggestion candidates and translation bulk-confirm IDs cap at 500; validate-entity parents cap at 100. |
| #137 | `worker-lint-test-isolation` | Worker lint tests no longer read the real repository directory. |
| #138 | `bound-text-bodies` | PR descriptions, reviews, comments, merge messages, and suggestion texts cap at GitHub's 65,536-character body limit. |
| #139 | `ssrf-shared-address-space` | The LLM SSRF guard now rejects every non-global address, including `100.64.0.0/10`, plus multicast and site-local, and always blocks `100.100.100.200`. |
| #140 | `format-tests` | `ruff format` on 14 test files that drifted from the pre-commit hook. |
| #141 | `suggestion-commit-subject` | Client entity labels fold onto one commit-subject line, so a newline cannot append trailers; IRI and label cap at 2,000. |

PR #77, named in the session brief, merged on 31 October 2026; it needs nothing.

## Evidence

Each branch ran the same gates at its head on Python 3.11 with the locked dev group, with no PostgreSQL or Redis running:

- `bash scripts/ci-local.sh`: exit 0 on every branch (ruff, format, mypy strict, pyright 0 errors).
- `uv run pytest tests/ -q --cov=ontokit`: 4,874 to 4,926 passed, 205 skipped. One failure on each branch except #132: `test_review_lookup_is_scoped_to_requested_project[get]`, the test #132 fixes. On `dev` it needs a live PostgreSQL.

Every PR body lists its own counts and a red-before check, run against the pre-change code.

## Held for private handling

This session held one finding back. This public file names neither its area nor its severity. Following `SECURITY.md`, this session pushed no branch, opened no PR, and filed no advisory for it. The owner holds a patch with tests and decides the disclosure route.

## Findings left open

- **Read paths create repositories.** `BareOntologyRepository.repo` initializes a bare repository on first access, so `get_default_branch(project_id)` creates an empty repository for any project that has none. Lazy init backs repository creation, so this needs a design call, not a drive-by fix.
- **CI formats `ontokit/` only.** The pre-commit hook formats `tests/` as well, so tests drift. Adding `tests/` to the CI check touches workflow configuration.
- **Ruff versions differ.** Pre-commit pins ruff 0.15.1; `uv.lock` pins 0.16.4. Both agree on the tree today.

## Decisions and assumptions

| Item | Decision |
| --- | --- |
| Bulk caps | 500 items, matching the compare-review bulk decision route. |
| Text caps | 65,536 characters, GitHub's body limit, so accepted text can always mirror. |
| Response models | Stay unbounded, so rows stored before these caps still serialize. |
| Entity labels | Normalized, not rejected: a stray newline still saves, on one line. |
| `model_tier` | Literal `quality` or `cheap`, as the schema comment already documented. |

## Next step

Review and merge #132 first; it turns the local suite green without a database. Then merge #133 ahead of #134. The rest are independent. Then decide the private finding's disclosure route.

## Resume

This file is the whole handoff; no private companion exists. Branches and pull requests carry the work.
