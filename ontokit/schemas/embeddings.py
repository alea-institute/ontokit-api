"""Pydantic schemas for embedding management and semantic search."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from ontokit.core.limits import MAX_BULK_REQUEST_ITEMS, MAX_IRI_LENGTH
from ontokit.schemas.llm import MAX_PROVIDER_API_KEY_LENGTH

EmbeddingProvider = Literal["local", "openai", "voyage"]


class EmbeddingConfig(BaseModel):
    provider: EmbeddingProvider
    model_name: str
    api_key_set: bool
    dimensions: int
    auto_embed_on_save: bool
    monthly_budget_usd: float | None = None
    daily_cap_usd: float | None = None
    last_full_embed_at: str | None = None


class EmbeddingConfigUpdate(BaseModel):
    provider: EmbeddingProvider | None = None
    # Matches the ``project_embedding_configs.model_name`` column.
    model_name: str | None = Field(default=None, max_length=200)
    api_key: str | None = Field(default=None, max_length=MAX_PROVIDER_API_KEY_LENGTH)  # write-only
    auto_embed_on_save: bool | None = None
    # Finite and non-negative: NaN would silently disable the cap.
    monthly_budget_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    daily_cap_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class EmbeddingStatus(BaseModel):
    total_entities: int
    embedded_entities: int
    coverage_percent: float
    provider: str
    model_name: str
    job_in_progress: bool
    job_progress_percent: float | None = None
    last_full_embed_at: str | None = None


class EmbeddingGenerateResponse(BaseModel):
    job_id: str


class SemanticSearchResult(BaseModel):
    iri: str
    label: str
    entity_type: str
    score: float
    deprecated: bool = False


class SemanticSearchResponse(BaseModel):
    results: list[SemanticSearchResult]
    search_mode: Literal["semantic", "hybrid", "text_fallback"]


class SimilarEntity(BaseModel):
    iri: str
    label: str
    entity_type: str
    score: float
    deprecated: bool = False


_IRI = Annotated[str, StringConstraints(max_length=MAX_IRI_LENGTH)]


class RankSuggestionRequest(BaseModel):
    context_iri: _IRI
    # Candidates bind one SQL parameter each; asyncpg refuses more than 32,767.
    candidates: list[_IRI] = Field(max_length=MAX_BULK_REQUEST_ITEMS)
    relationship: Literal["parent", "equivalent", "domain", "range"]
    branch: str | None = Field(default=None, max_length=255)


class RankedCandidate(BaseModel):
    iri: str
    label: str
    score: float


class SemanticSearchResultWithBranch(BaseModel):
    """Semantic search result that includes the branch — used for cross-branch duplicate detection (DEDUP-08)."""

    iri: str
    label: str
    entity_type: str
    score: float
    deprecated: bool = False
    branch: str
    embedding_text: str
