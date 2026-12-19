"""Duplicate-check request fields carry the same bounds as the stored decision."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from ontokit.core.limits import MAX_ENTITY_TYPE_LENGTH, MAX_IRI_LENGTH, MAX_LABEL_LENGTH
from ontokit.schemas.duplicate_check import DistinctDecisionMarkRequest, DuplicateCheckRequest

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
URL = f"/api/v1/projects/{PROJECT_ID}/duplicate-check"

_LIMITS = {
    "label": MAX_LABEL_LENGTH,
    "entity_type": MAX_ENTITY_TYPE_LENGTH,
    "parent_iri": MAX_IRI_LENGTH,
    "proposed_iri": MAX_IRI_LENGTH,
}


def _check(**overrides: Any) -> DuplicateCheckRequest:
    return DuplicateCheckRequest.model_validate({"label": "Contract"} | overrides)


@pytest.mark.parametrize(("field", "limit"), _LIMITS.items())
def test_accepts_value_at_limit(field: str, limit: int) -> None:
    assert len(getattr(_check(**{field: "x" * limit}), field)) == limit


@pytest.mark.parametrize(("field", "limit"), _LIMITS.items())
def test_rejects_value_over_limit(field: str, limit: int) -> None:
    with pytest.raises(ValidationError):
        _check(**{field: "x" * (limit + 1)})


def test_defaults_unchanged() -> None:
    request = _check()
    assert request.entity_type == "class"
    assert request.parent_iri is None
    assert request.proposed_iri is None


@pytest.mark.parametrize("field", ["label", "entity_type", "parent_iri", "proposed_iri"])
def test_check_limits_match_distinct_decision_limits(field: str) -> None:
    """Anything a check accepts must fit the follow-up mark-distinct request."""

    def max_length(model: type[Any], name: str) -> int:
        metadata = model.model_fields[name].metadata
        return next(m.max_length for m in metadata if hasattr(m, "max_length"))

    assert max_length(DuplicateCheckRequest, field) == max_length(
        DistinctDecisionMarkRequest, field
    )


def test_route_rejects_oversized_label_before_access_check(
    authed_client: tuple[TestClient, AsyncMock],
) -> None:
    client, db = authed_client
    with (
        patch("ontokit.api.routes.duplicate_check.get_project_service") as project_service,
        patch("ontokit.api.routes.duplicate_check.DuplicateCheckService") as service_cls,
    ):
        response = client.post(URL, json={"label": "x" * (MAX_LABEL_LENGTH + 1)})
    assert response.status_code == 422
    project_service.assert_not_called()
    service_cls.assert_not_called()
    db.execute.assert_not_awaited()
