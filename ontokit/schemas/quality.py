"""Pydantic schemas for quality checks (cross-references, consistency, duplicates)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

# --- Cross-References ---

ReferenceContext = Literal[
    "parent_iris",
    "domain_iris",
    "range_iris",
    "type_iris",
    "equivalent_iris",
    "disjoint_iris",
    "some_values_from",
    "annotation_value",
    "see_also",
    "inverse_of",
    "parent_property_iris",
    "restriction",
    "expression_member",
    "property_value",
]

CONTEXT_LABELS: dict[str, str] = {
    "parent_iris": "As parent class",
    "domain_iris": "As property domain",
    "range_iris": "As property range",
    "type_iris": "As instance type",
    "equivalent_iris": "As equivalent class",
    "disjoint_iris": "As disjoint class",
    "some_values_from": "In restriction (someValuesFrom)",
    "annotation_value": "As annotation value",
    "see_also": "Referenced via seeAlso",
    "inverse_of": "As inverse property",
    "parent_property_iris": "As parent property",
    "restriction": "In another restriction",
    "expression_member": "In a class or property expression",
    "property_value": "As property value",
}


class CrossReference(BaseModel):
    source_iri: str
    source_type: str
    source_label: str | None = None
    reference_context: ReferenceContext


class CrossReferenceGroup(BaseModel):
    context: ReferenceContext
    context_label: str
    references: list[CrossReference]


class CrossReferencesResponse(BaseModel):
    target_iri: str
    total: int
    groups: list[CrossReferenceGroup]


# --- Latest run ---

# "none" also covers a run whose record expired.
LastRun = Literal["none", "running", "failed", "finished"]
_LAST_RUN_DESCRIPTION = (
    "The latest run for this branch. While it is running, or after it failed, the "
    "findings and checked_at are those of the run before it, if one is still stored."
)

# --- Consistency ---

ConsistencyRuleId = Literal[
    "orphan_class",
    "cycle_detect",
    "unused_property",
    "missing_label",
    "missing_comment",
    "orphan_individual",
    "empty_domain",
    "empty_range",
    "duplicate_label",
    "deprecated_parent",
    "dangling_ref",
    "multi_root",
]


class ConsistencyIssue(BaseModel):
    rule_id: ConsistencyRuleId
    severity: Literal["error", "warning", "info"]
    entity_iri: str
    entity_type: str
    message: str
    details: dict[str, Any] | None = None


class ConsistencyCheckResult(BaseModel):
    project_id: str
    branch: str
    issues: list[ConsistencyIssue]
    checked_at: str | None = Field(
        ...,
        description=(
            "When the check finished. Null when no finished check is stored for this branch: "
            "it never ran, or its result expired after ten minutes."
        ),
    )
    duration_ms: float
    commit_hash: str | None = Field(
        default=None,
        description="Commit whose content was checked. Null when unknown.",
    )
    is_current: bool | None = Field(
        default=None,
        description=(
            "Whether the branch still points at `commit_hash`. False means that the ontology "
            "has changed since. Null when no check is stored, when its commit is unknown, "
            "and in a job's own result."
        ),
    )


class LatestConsistencyCheck(ConsistencyCheckResult):
    last_run: LastRun = Field(..., description=_LAST_RUN_DESCRIPTION)


class ConsistencyCheckTriggerResponse(BaseModel):
    job_id: str


# --- Duplicate Detection ---


class DuplicateEntity(BaseModel):
    iri: str
    label: str
    entity_type: str


class DuplicateCluster(BaseModel):
    entities: list[DuplicateEntity]
    similarity: float


class DuplicateDetectionTriggerResponse(BaseModel):
    job_id: str


class DuplicateDetectionResult(BaseModel):
    clusters: list[DuplicateCluster]
    threshold: float
    checked_at: str | None = Field(
        ...,
        description=(
            "When detection finished. Null when no finished run is stored for this branch: "
            "it never ran, or its result expired after ten minutes."
        ),
    )
    commit_hash: str | None = Field(
        default=None,
        description="Commit whose content was checked. Null when unknown.",
    )
    is_current: bool | None = Field(
        default=None,
        description=(
            "Whether the branch still points at `commit_hash`. False means that the ontology "
            "has changed since. Null when no check is stored, when its commit is unknown, "
            "and in a job's own result."
        ),
    )


class LatestDuplicateDetection(DuplicateDetectionResult):
    last_run: LastRun = Field(..., description=_LAST_RUN_DESCRIPTION)


# --- Shared job status ---


class QualityJobPendingResponse(BaseModel):
    job_id: str
    status: Literal["pending"] = "pending"
