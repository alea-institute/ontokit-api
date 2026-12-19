"""Validate-entity label and namespace carry upper bounds."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from ontokit.core.limits import MAX_IRI_LENGTH, MAX_LABEL_LENGTH
from ontokit.schemas.generation import ValidateEntityRequest

PROJECT_ID = "12345678-1234-5678-1234-567812345678"
URL = f"/api/v1/projects/{PROJECT_ID}/llm/validate-entity"
IRI = "https://example.test/C"

_LIMITS = {"label": MAX_LABEL_LENGTH, "namespace": MAX_IRI_LENGTH}


def _validate(**overrides: Any) -> ValidateEntityRequest:
    body: dict[str, Any] = {"label": "C", "parent_iris": [IRI], "labels": []}
    return ValidateEntityRequest.model_validate(body | overrides)


@pytest.mark.parametrize(("field", "limit"), _LIMITS.items())
def test_accepts_value_at_limit(field: str, limit: int) -> None:
    assert len(getattr(_validate(**{field: "x" * limit}), field)) == limit


@pytest.mark.parametrize(("field", "limit"), _LIMITS.items())
def test_rejects_value_over_limit(field: str, limit: int) -> None:
    with pytest.raises(ValidationError):
        _validate(**{field: "x" * (limit + 1)})


def test_namespace_stays_optional() -> None:
    assert _validate().namespace is None


@pytest.mark.parametrize(("field", "limit"), _LIMITS.items())
def test_route_rejects_oversized_field_before_membership_check(
    authed_client: tuple[TestClient, AsyncMock], field: str, limit: int
) -> None:
    client, db = authed_client
    body = {"label": "C", "parent_iris": [IRI], "labels": [], field: "x" * (limit + 1)}
    with (
        patch("ontokit.api.routes.generation._load_project", new_callable=AsyncMock) as load,
        patch(
            "ontokit.api.routes.generation._require_project_member", new_callable=AsyncMock
        ) as member,
    ):
        response = client.post(URL, json=body)
    assert response.status_code == 422
    load.assert_not_awaited()
    member.assert_not_awaited()
    db.execute.assert_not_awaited()
