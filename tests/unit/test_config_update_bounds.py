"""Bounds on the write-only LLM and embedding configuration updates.

Oversized strings would reach bounded columns and fail as database errors, and a
NaN budget would slip past ``spend >= cap`` checks while reading back as null.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from ontokit.schemas.embeddings import EmbeddingConfigUpdate
from ontokit.schemas.llm import MAX_PROVIDER_API_KEY_LENGTH, LLMConfigUpdate

PROJECT_ID = "12345678-1234-5678-1234-567812345678"

BUDGET_FIELDS = ("monthly_budget_usd", "daily_cap_usd")
BAD_BUDGETS = (float("nan"), float("inf"), float("-inf"), -0.01)


@pytest.mark.parametrize("model", [LLMConfigUpdate, EmbeddingConfigUpdate])
@pytest.mark.parametrize("field", BUDGET_FIELDS)
@pytest.mark.parametrize("value", BAD_BUDGETS, ids=repr)
def test_budget_rejects_non_finite_and_negative(
    model: type[LLMConfigUpdate | EmbeddingConfigUpdate], field: str, value: float
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate({field: value})


@pytest.mark.parametrize("model", [LLMConfigUpdate, EmbeddingConfigUpdate])
@pytest.mark.parametrize("field", BUDGET_FIELDS)
@pytest.mark.parametrize("value", [None, 0, 0.0, 12.5])
def test_budget_accepts_null_zero_and_positive(
    model: type[LLMConfigUpdate | EmbeddingConfigUpdate], field: str, value: float | None
) -> None:
    assert getattr(model.model_validate({field: value}), field) == value


@pytest.mark.parametrize(
    ("model", "field", "limit"),
    [
        (LLMConfigUpdate, "model", 200),
        (LLMConfigUpdate, "base_url", 500),
        (LLMConfigUpdate, "api_key", MAX_PROVIDER_API_KEY_LENGTH),
        (EmbeddingConfigUpdate, "model_name", 200),
        (EmbeddingConfigUpdate, "api_key", MAX_PROVIDER_API_KEY_LENGTH),
    ],
)
def test_string_fields_fit_their_columns(
    model: type[LLMConfigUpdate | EmbeddingConfigUpdate], field: str, limit: int
) -> None:
    assert getattr(model.model_validate({field: "x" * limit}), field) == "x" * limit
    with pytest.raises(ValidationError):
        model.model_validate({field: "x" * (limit + 1)})


@pytest.mark.parametrize("tier", ["quality", "cheap", None])
def test_model_tier_accepts_documented_values(tier: str | None) -> None:
    assert LLMConfigUpdate.model_validate({"model_tier": tier}).model_tier == tier


@pytest.mark.parametrize("tier", ["fast", "QUALITY", "", "x" * 21])
def test_model_tier_rejects_unknown_values(tier: str) -> None:
    with pytest.raises(ValidationError):
        LLMConfigUpdate.model_validate({"model_tier": tier})


def _put_raw(client: TestClient, path: str, body: dict[str, Any]) -> Any:
    return client.put(path, content=json.dumps(body), headers={"content-type": "application/json"})


@pytest.mark.parametrize(
    "body",
    [{"monthly_budget_usd": -5}, {"daily_cap_usd": -0.5}, {"model_name": "m" * 201}],
    ids=["negative-budget", "negative-cap", "long-model"],
)
def test_embedding_config_route_rejects_before_service(
    authed_client: tuple[TestClient, AsyncMock], body: dict[str, Any]
) -> None:
    # Bare NaN/Infinity tokens also answer 422 at the route once the app-wide
    # RequestValidationError handler can serialize them; the schema tests above
    # pin the rejection itself.
    client, _ = authed_client
    with (
        patch("ontokit.api.routes.embeddings.EmbeddingService") as service_cls,
        patch(
            "ontokit.api.routes.embeddings._verify_write_access", new_callable=AsyncMock
        ) as verify,
    ):
        response = _put_raw(client, f"/api/v1/projects/{PROJECT_ID}/embeddings/config", body)
    assert response.status_code == 422
    verify.assert_not_awaited()
    service_cls.return_value.update_config.assert_not_called()


@pytest.mark.parametrize(
    "body",
    [
        {"monthly_budget_usd": -1},
        {"daily_cap_usd": -1},
        {"model_tier": "fast"},
        {"model": "m" * 201},
    ],
    ids=["negative-budget", "negative-cap", "unknown-tier", "long-model"],
)
def test_llm_config_route_rejects_before_any_lookup(
    authed_client: tuple[TestClient, AsyncMock], body: dict[str, Any]
) -> None:
    client, db = authed_client
    with patch(
        "ontokit.api.routes.llm._require_owner_or_admin", new_callable=AsyncMock
    ) as require_admin:
        response = _put_raw(client, f"/api/v1/projects/{PROJECT_ID}/llm/config", body)
    assert response.status_code == 422
    require_admin.assert_not_awaited()
    db.commit.assert_not_awaited()


def test_llm_config_route_still_accepts_valid_update(
    authed_client: tuple[TestClient, AsyncMock],
) -> None:
    client, db = authed_client
    config = MagicMock(
        provider="openai",
        model="gpt-x",
        model_tier="cheap",
        api_key_encrypted=None,
        base_url=None,
        monthly_budget_usd=0.0,
        daily_cap_usd=None,
    )
    with (
        patch("ontokit.api.routes.llm._require_owner_or_admin", new_callable=AsyncMock),
        patch("ontokit.api.routes.llm.load_visible_project", new_callable=AsyncMock),
        patch("ontokit.api.routes.llm.require_user_managed_project"),
        patch(
            "ontokit.api.routes.llm._get_llm_config",
            new_callable=AsyncMock,
            return_value=config,
        ),
    ):
        response = _put_raw(
            client,
            f"/api/v1/projects/{PROJECT_ID}/llm/config",
            {"model_tier": "cheap", "monthly_budget_usd": 0},
        )
    assert response.status_code == 200, response.text
    assert response.json()["model_tier"] == "cheap"
    assert response.json()["monthly_budget_usd"] == 0.0
    db.commit.assert_awaited()
