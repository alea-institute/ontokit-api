"""Request lists that fan out into per-item work carry an upper bound."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from ontokit.core.limits import MAX_BULK_REQUEST_ITEMS, MAX_IRI_LENGTH, MAX_VALIDATE_PARENT_IRIS
from ontokit.schemas.embeddings import RankSuggestionRequest
from ontokit.schemas.generation import ValidateEntityRequest
from ontokit.schemas.translation import TranslationBulkConfirmRequest

PROJECT_ID = "12345678-1234-5678-1234-567812345678"
IRI = "https://example.test/C"


def _rank(**overrides: Any) -> RankSuggestionRequest:
    body: dict[str, Any] = {"context_iri": IRI, "candidates": [IRI], "relationship": "parent"}
    return RankSuggestionRequest.model_validate(body | overrides)


def _validate(**overrides: Any) -> ValidateEntityRequest:
    body: dict[str, Any] = {"label": "C", "parent_iris": [IRI], "labels": []}
    return ValidateEntityRequest.model_validate(body | overrides)


class TestRankSuggestionRequest:
    def test_accepts_bulk_limit(self) -> None:
        assert len(_rank(candidates=[IRI] * MAX_BULK_REQUEST_ITEMS).candidates) == 500

    def test_rejects_over_bulk_limit(self) -> None:
        with pytest.raises(ValidationError):
            _rank(candidates=[IRI] * (MAX_BULK_REQUEST_ITEMS + 1))

    @pytest.mark.parametrize("field", ["context_iri", "candidates"])
    def test_rejects_iri_over_column_length(self, field: str) -> None:
        long_iri = "x" * (MAX_IRI_LENGTH + 1)
        with pytest.raises(ValidationError):
            _rank(**{field: [long_iri] if field == "candidates" else long_iri})

    def test_rejects_long_branch(self) -> None:
        assert _rank(branch="b" * 255).branch
        with pytest.raises(ValidationError):
            _rank(branch="b" * 256)

    def test_empty_candidates_still_allowed(self) -> None:
        # The service answers [] for no candidates; keep that contract.
        assert _rank(candidates=[]).candidates == []


class TestTranslationBulkConfirmRequest:
    def test_accepts_bulk_limit(self) -> None:
        ids = [uuid4() for _ in range(MAX_BULK_REQUEST_ITEMS)]
        assert len(TranslationBulkConfirmRequest(branch="main", record_ids=ids).record_ids) == 500

    def test_rejects_over_bulk_limit(self) -> None:
        ids = [uuid4() for _ in range(MAX_BULK_REQUEST_ITEMS + 1)]
        with pytest.raises(ValidationError):
            TranslationBulkConfirmRequest(branch="main", record_ids=ids)


class TestValidateEntityRequest:
    def test_accepts_parent_limit(self) -> None:
        assert len(_validate(parent_iris=[IRI] * MAX_VALIDATE_PARENT_IRIS).parent_iris) == 100

    def test_rejects_over_parent_limit(self) -> None:
        with pytest.raises(ValidationError):
            _validate(parent_iris=[IRI] * (MAX_VALIDATE_PARENT_IRIS + 1))

    def test_rejects_long_iris(self) -> None:
        long_iri = "x" * (MAX_IRI_LENGTH + 1)
        with pytest.raises(ValidationError):
            _validate(parent_iris=[long_iri])
        with pytest.raises(ValidationError):
            _validate(entity_iri=long_iri)

    def test_rejects_over_label_limit(self) -> None:
        labels = [{"lang": "en", "value": "C"}] * (MAX_BULK_REQUEST_ITEMS + 1)
        with pytest.raises(ValidationError):
            _validate(labels=labels)


def test_rank_route_rejects_oversized_candidates_before_access_check(
    authed_client: tuple[TestClient, AsyncMock],
) -> None:
    client, db = authed_client
    with patch(
        "ontokit.api.routes.semantic_search._verify_access", new_callable=AsyncMock
    ) as verify:
        response = client.post(
            f"/api/v1/projects/{PROJECT_ID}/entities/rank-suggestions",
            json={
                "context_iri": IRI,
                "candidates": [IRI] * (MAX_BULK_REQUEST_ITEMS + 1),
                "relationship": "parent",
            },
        )
    assert response.status_code == 422
    verify.assert_not_awaited()
    db.execute.assert_not_awaited()


def test_bulk_confirm_route_rejects_oversized_batch_before_any_review(
    authed_client: tuple[TestClient, AsyncMock],
) -> None:
    client, db = authed_client
    with patch("ontokit.api.routes.translation._review_record", new_callable=AsyncMock) as review:
        response = client.post(
            f"/api/v1/projects/{PROJECT_ID}/translation/records/confirm-bulk",
            json={
                "branch": "main",
                "record_ids": [str(uuid4()) for _ in range(MAX_BULK_REQUEST_ITEMS + 1)],
            },
        )
    assert response.status_code == 422
    review.assert_not_awaited()
    db.commit.assert_not_awaited()
