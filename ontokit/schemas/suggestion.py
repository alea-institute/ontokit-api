"""Suggestion session schemas for request/response validation."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from ontokit.core.limits import MAX_TEXT_BODY_LENGTH, MAX_TURTLE_PAYLOAD_BYTES
from ontokit.schemas.trust import TrustTier

# Match the String(2000) IRI columns and the distinct-decision label bound.
MAX_IRI_LENGTH = 2000
MAX_LABEL_LENGTH = 2000


CommitHash = Annotated[
    str,
    Field(min_length=40, max_length=40, pattern=r"^[0-9a-fA-F]{40}$"),
    AfterValidator(str.lower),
]


class SuggestionSessionResponse(BaseModel):
    """Response when creating or reopening a suggestion session."""

    session_id: str
    branch: str
    created_at: datetime
    beacon_token: str

    model_config = ConfigDict(from_attributes=True)


class SuggestionSaveRequest(BaseModel):
    """Request body for saving content to a suggestion session."""

    content: str = Field(
        ...,
        max_length=MAX_TURTLE_PAYLOAD_BYTES,
        description="Full Turtle source content",
    )
    entity_iri: str = Field(
        ..., max_length=MAX_IRI_LENGTH, description="IRI of the entity being modified"
    )
    entity_label: str = Field(
        ..., max_length=MAX_LABEL_LENGTH, description="Human-readable label of the entity"
    )
    mints_entity: bool = Field(
        default=False,
        description=(
            "Legacy UI hint indicating a new class or property. The server independently "
            "derives minting from the branch diff and does not trust this value."
        ),
    )
    base_revision: CommitHash | None = Field(
        default=None,
        description=(
            "Commit this edit started from: the revision of the file read, or the commit_hash "
            "of the last save. When the branch has moved since, the save answers 409 instead "
            "of overwriting the newer edit. Without it, the save always overwrites."
        ),
    )


class SuggestionSaveResponse(BaseModel):
    """Response after saving to a suggestion session."""

    commit_hash: str
    branch: str
    changes_count: int


class SuggestionSubmitRequest(BaseModel):
    """Request body for submitting a suggestion session as a PR."""

    summary: str | None = Field(
        default=None,
        max_length=MAX_TEXT_BODY_LENGTH,
        description="Optional summary describing the changes",
    )


class SuggestionSubmitResponse(BaseModel):
    """Response after submitting a suggestion session."""

    pr_number: int
    pr_url: str | None = None
    status: str


class SuggestionUser(BaseModel):
    """User info embedded in session summaries."""

    id: str
    name: str | None = None
    email: str | None = None


class SuggestionSessionSummary(BaseModel):
    """Summary of a suggestion session for list endpoint."""

    session_id: str
    branch: str
    changes_count: int
    last_activity: datetime
    entities_modified: list[str]
    status: str
    pr_number: int | None = None
    pr_url: str | None = None
    github_pr_url: str | None = None
    submitter: SuggestionUser | None = None
    reviewer: SuggestionUser | None = None
    reviewer_feedback: str | None = None
    reviewed_at: datetime | None = None
    revision: int | None = None
    summary: str | None = None
    is_anonymous: bool = False
    # Trust ladder (R9): provenance is self-evident on every review row.
    submitter_tier: TrustTier | None = None
    is_llm_generated: bool = False
    auto_accept_after: datetime | None = None
    auto_accept_halted_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class SuggestionSessionListResponse(BaseModel):
    """Response for listing suggestion sessions."""

    items: list[SuggestionSessionSummary]


class SuggestionBeaconRequest(BaseModel):
    """Request body for beacon save (sendBeacon flush)."""

    session_id: str
    content: str = Field(..., max_length=MAX_TURTLE_PAYLOAD_BYTES)
    base_revision: CommitHash | None = Field(
        default=None,
        description=(
            "Commit this edit started from. When the branch has moved since, "
            "the flush is dropped instead of overwriting the newer edit."
        ),
    )


# --- Review request schemas ---


class SuggestionRejectRequest(BaseModel):
    """Request body for rejecting a suggestion session."""

    reason: str = Field(
        ..., min_length=1, max_length=MAX_TEXT_BODY_LENGTH, description="Reason for rejection"
    )


class SuggestionRequestChangesRequest(BaseModel):
    """Request body for requesting changes on a suggestion session."""

    feedback: str = Field(
        ..., min_length=1, max_length=MAX_TEXT_BODY_LENGTH, description="Feedback for the suggester"
    )


class SuggestionResubmitRequest(BaseModel):
    """Request body for resubmitting a suggestion session."""

    summary: str | None = Field(
        default=None, max_length=MAX_TEXT_BODY_LENGTH, description="Updated summary"
    )


# --- Triage queue schemas (R9) ---


class SuggestionQueue(StrEnum):
    """Which review queue a listing targets."""

    TRIAGE = "triage"
    REVIEW = "review"


class BulkReviewAction(StrEnum):
    """What a bulk review pass does to each selected session."""

    ACCEPT = "accept"
    DISMISS = "dismiss"


class BulkReviewRequest(BaseModel):
    """Bulk accept or dismiss for the triage queue."""

    session_ids: list[str] = Field(..., min_length=1, max_length=100)
    action: BulkReviewAction
    note: str | None = Field(default=None, max_length=1000)


class BulkReviewFailure(BaseModel):
    """One session that could not be processed, and why."""

    session_id: str
    reason: str


class BulkReviewResponse(BaseModel):
    """Partial-success result: one stale session must not abort the batch."""

    action: BulkReviewAction
    succeeded: list[str]
    failed: list[BulkReviewFailure]


class SuggestionCapabilitiesResponse(BaseModel):
    """What the caller may do on this project, and how trust is earned."""

    tier: TrustTier
    can_suggest: bool
    can_mint_entities: bool
    promotion_threshold: int
    accepted_count: int
    auto_accept_enabled: bool
    auto_accept_quiet_days: int
    verification_required: bool = False
