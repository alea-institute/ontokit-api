"""Pydantic schemas for LLM configuration, status, and usage reporting."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

MAX_PROVIDER_API_KEY_LENGTH = 4096
"""Upper bound on a write-only provider API key; real keys run well under 300 characters."""


class LLMProviderType(StrEnum):
    """Supported LLM provider types. Mirrors folio-enrich/folio-mapper exactly."""

    openai = "openai"
    anthropic = "anthropic"
    google = "google"
    mistral = "mistral"
    cohere = "cohere"
    meta_llama = "meta_llama"
    ollama = "ollama"
    lmstudio = "lmstudio"
    custom = "custom"
    groq = "groq"
    xai = "xai"
    github_models = "github_models"
    llamafile = "llamafile"


class LLMConfigResponse(BaseModel):
    """Public representation of a project's LLM config — never exposes the raw key."""

    provider: LLMProviderType
    model: str | None = None
    model_tier: str  # "quality" | "cheap"
    # True if a project-level API key is stored (does NOT return the key itself)
    api_key_set: bool
    base_url: str | None = None
    monthly_budget_usd: float | None = None
    daily_cap_usd: float | None = None


class LLMConfigUpdate(BaseModel):
    """Request body for updating a project's LLM configuration."""

    provider: LLMProviderType | None = None
    # Lengths match the ``project_llm_configs`` columns, so an oversized value
    # answers 422 rather than a database truncation error.
    model: str | None = Field(default=None, max_length=200)
    model_tier: Literal["quality", "cheap"] | None = None
    # Write-only — if provided, will be encrypted and stored
    api_key: str | None = Field(default=None, max_length=MAX_PROVIDER_API_KEY_LENGTH)
    base_url: str | None = Field(default=None, max_length=500)
    # NaN would silently disable enforcement (spend >= NaN is never true), and a
    # negative or infinite cap is never meaningful.
    monthly_budget_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    daily_cap_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class LLMStatusResponse(BaseModel):
    """LLM feature availability status for the current project."""

    configured: bool
    provider: LLMProviderType | None = None
    budget_exhausted: bool
    daily_remaining: int | None = None  # None means uncapped
    monthly_budget_usd: float | None = None
    monthly_spent_usd: float
    burn_rate_daily_usd: float


class MemberFlagsUpdate(BaseModel):
    """Request body for toggling per-member capability flags (ROLE-03)."""

    can_self_merge_structural: bool


class MemberFlagsResponse(BaseModel):
    """Current per-member capability flags after an update."""

    user_id: str
    can_self_merge_structural: bool


class LLMUserUsage(BaseModel):
    """Per-user aggregated LLM usage for the usage dashboard."""

    user_id: str
    user_name: str | None = None
    calls_today: int
    calls_this_month: int
    cost_this_month_usd: float
    is_byo_key: bool


class LLMUsageResponse(BaseModel):
    """Project-level LLM usage summary for the usage dashboard."""

    total_calls: int
    total_cost_usd: float
    budget_consumed_pct: float  # 0–100; None if no budget set returns 0
    burn_rate_daily_usd: float
    users: list[LLMUserUsage]


class LLMAuditEntry(BaseModel):
    """Single audit log entry for the usage history table."""

    timestamp: datetime
    user_id: str
    model: str
    provider: str
    endpoint: str
    input_tokens: int
    output_tokens: int
    cost_estimate_usd: float
    is_byo_key: bool


class LLMProviderInfo(BaseModel):
    """Static metadata about a provider for the dropdown UI."""

    provider: LLMProviderType
    display_name: str
    requires_api_key: bool
    # Lucide icon name for the provider logo in the UI
    icon_name: str


class LLMKnownModel(BaseModel):
    """Well-known model entry for a given provider."""

    provider: LLMProviderType
    model_id: str
    display_name: str
    tier: str  # "quality" | "cheap"
