"""Shared resource ceilings for ontology payloads and anonymous sessions."""

# Imported ontologies are capped at 50 MiB. Editor saves carry the same full
# Turtle document, so they use the same ceiling rather than inventing a second
# incompatible document-size contract.
MAX_TURTLE_PAYLOAD_BYTES = 50 * 1024 * 1024

# Anonymous saves wrap the full Turtle document in JSON. Leave bounded room for
# the JSON syntax and route metadata while retaining the decoded-content limit
# above as the authoritative ontology ceiling.
MAX_ANONYMOUS_REQUEST_BYTES = MAX_TURTLE_PAYLOAD_BYTES + 64 * 1024

# Allow multipart framing and form metadata around a full-size draft file.
MAX_DRAFT_REQUEST_BYTES = MAX_TURTLE_PAYLOAD_BYTES + 64 * 1024

# Anonymous sessions are intentionally finite even when individual documents
# are small. These caps bound Git history growth and cumulative request work.
MAX_ANONYMOUS_SESSION_COMMITS = 100
MAX_ANONYMOUS_SESSION_BYTES = 250 * 1024 * 1024

# Free-text bodies (pull request descriptions, reviews, comments, suggestion
# summaries and review notes). 65,536 characters is GitHub's limit for issue,
# pull request, and comment bodies, so anything accepted here can also mirror.
MAX_TEXT_BODY_LENGTH = 65_536

# Lint configuration lists rule IDs from a fixed registry (19 rules today, the
# longest 30 characters). The caps leave room for registry growth and bound the
# error message that echoes unknown IDs back to the caller.
MAX_LINT_ENABLED_RULES = 100
MAX_LINT_RULE_ID_LENGTH = 64

# Semantic search embeds the raw query text, which costs tokens against the
# caller's embedding budget. 500 matches the widest indexed entity label
# (String(500) on entity embeddings) and leaves headroom over the 200-character
# entity search box. Branch names use the 255-character bound shared by every
# other branch field in the API.
MAX_SEMANTIC_QUERY_LENGTH = 500
MAX_BRANCH_NAME_LENGTH = 255

# Request lists that fan out into per-item work (one query, one review, one git
# write) are capped so a single request cannot run unbounded. 500 matches the
# compare-review bulk decision route; IRIs match the String(2000) IRI columns.
MAX_BULK_REQUEST_ITEMS = 500
MAX_VALIDATE_PARENT_IRIS = 100
MAX_IRI_LENGTH = 2000

# Entity labels match the suggestion and distinct-decision label contract, and
# entity types match the distinct-decision column, so a duplicate check accepts
# exactly what the follow-up "mark distinct" request can store.
MAX_LABEL_LENGTH = 2000
MAX_ENTITY_TYPE_LENGTH = 100
