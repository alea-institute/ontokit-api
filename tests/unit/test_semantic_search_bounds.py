"""Semantic-search query parameters carry upper bounds."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from ontokit.core.limits import MAX_BRANCH_NAME_LENGTH, MAX_SEMANTIC_QUERY_LENGTH
from ontokit.schemas.embeddings import SemanticSearchResponse

PROJECT_ID = "12345678-1234-5678-1234-567812345678"
SEARCH_URL = f"/api/v1/projects/{PROJECT_ID}/search/semantic"
SIMILAR_URL = f"/api/v1/projects/{PROJECT_ID}/entities/https%3A%2F%2Fexample.test%2FC/similar"


def _search(client: TestClient, **params: Any) -> tuple[int, AsyncMock, MagicMock]:
    service = MagicMock()
    service.semantic_search = AsyncMock(
        return_value=SemanticSearchResponse(results=[], search_mode="text_fallback")
    )
    with (
        patch(
            "ontokit.api.routes.semantic_search._verify_access", new_callable=AsyncMock
        ) as verify,
        patch("ontokit.api.routes.semantic_search.EmbeddingService", return_value=service),
    ):
        response = client.get(SEARCH_URL, params={"q": "contract", "branch": "main"} | params)
    return response.status_code, verify, service


def test_accepts_query_and_branch_at_limit(authed_client: tuple[TestClient, AsyncMock]) -> None:
    status, verify, service = _search(
        authed_client[0],
        q="q" * MAX_SEMANTIC_QUERY_LENGTH,
        branch="b" * MAX_BRANCH_NAME_LENGTH,
    )
    assert status == 200
    verify.assert_awaited_once()
    service.semantic_search.assert_awaited_once()


@pytest.mark.parametrize(
    ("param", "limit"),
    [("q", MAX_SEMANTIC_QUERY_LENGTH), ("branch", MAX_BRANCH_NAME_LENGTH)],
)
def test_rejects_param_over_limit_before_access_check(
    authed_client: tuple[TestClient, AsyncMock], param: str, limit: int
) -> None:
    status, verify, service = _search(authed_client[0], **{param: "x" * (limit + 1)})
    assert status == 422
    verify.assert_not_awaited()
    service.semantic_search.assert_not_awaited()


def test_similar_rejects_long_branch_before_access_check(
    authed_client: tuple[TestClient, AsyncMock],
) -> None:
    with (
        patch(
            "ontokit.api.routes.semantic_search._verify_access", new_callable=AsyncMock
        ) as verify,
        patch("ontokit.api.routes.semantic_search.EmbeddingService") as service_cls,
    ):
        response = authed_client[0].get(
            SIMILAR_URL, params={"branch": "b" * (MAX_BRANCH_NAME_LENGTH + 1)}
        )
    assert response.status_code == 422
    verify.assert_not_awaited()
    service_cls.return_value.find_similar.assert_not_called()


def test_branch_bound_matches_other_branch_fields() -> None:
    from ontokit.schemas.translation import TranslationBackfillRequest

    metadata = TranslationBackfillRequest.model_fields["branch"].metadata
    assert any(getattr(m, "max_length", None) == MAX_BRANCH_NAME_LENGTH for m in metadata)
