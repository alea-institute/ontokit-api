"""Free-text request bodies stop at GitHub's 65,536-character body limit.

Responses keep the unbounded base fields so rows stored before the bound
still serialize.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError

from ontokit.api.routes import pull_requests
from ontokit.core.limits import MAX_TEXT_BODY_LENGTH
from ontokit.main import app
from ontokit.schemas.pull_request import (
    CommentCreate,
    CommentResponse,
    CommentUpdate,
    PRCreate,
    PRMergeRequest,
    PRResponse,
    PRUpdate,
    ReviewCreate,
)
from ontokit.schemas.suggestion import (
    SuggestionRejectRequest,
    SuggestionRequestChangesRequest,
    SuggestionResubmitRequest,
    SuggestionSubmitRequest,
)

PROJECT_ID = "12345678-1234-5678-1234-567812345678"

CASES: list[tuple[type[BaseModel], str, dict[str, Any]]] = [
    (PRCreate, "description", {"title": "t", "source_branch": "s"}),
    (PRUpdate, "description", {}),
    (PRMergeRequest, "merge_message", {}),
    (ReviewCreate, "body", {"status": "commented"}),
    (CommentCreate, "body", {}),
    (CommentUpdate, "body", {}),
    (SuggestionSubmitRequest, "summary", {}),
    (SuggestionResubmitRequest, "summary", {}),
    (SuggestionRejectRequest, "reason", {}),
    (SuggestionRequestChangesRequest, "feedback", {}),
]
IDS = [f"{model.__name__}.{field}" for model, field, _ in CASES]


@pytest.mark.parametrize(("model", "field", "base"), CASES, ids=IDS)
def test_accepts_body_at_limit(model: type[BaseModel], field: str, base: dict[str, Any]) -> None:
    text = "x" * MAX_TEXT_BODY_LENGTH
    assert getattr(model.model_validate(base | {field: text}), field) == text


@pytest.mark.parametrize(("model", "field", "base"), CASES, ids=IDS)
def test_rejects_body_over_limit(model: type[BaseModel], field: str, base: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(base | {field: "x" * (MAX_TEXT_BODY_LENGTH + 1)})


def test_limit_is_githubs_body_limit() -> None:
    assert MAX_TEXT_BODY_LENGTH == 65_536


def test_responses_still_read_longer_legacy_rows() -> None:
    long_text = "x" * (MAX_TEXT_BODY_LENGTH + 10)
    now = datetime.now(UTC)
    comment = CommentResponse(
        body=long_text, id=uuid4(), pull_request_id=uuid4(), author_id="u", created_at=now
    )
    pr = PRResponse(
        title="t",
        description=long_text,
        id=uuid4(),
        project_id=uuid4(),
        pr_number=1,
        source_branch="s",
        target_branch="main",
        status="open",
        author_id="u",
        created_at=now,
    )
    assert comment.body == pr.description == long_text


@pytest.fixture
def pr_service() -> Iterator[MagicMock]:
    service = MagicMock()
    service.create_comment = AsyncMock()
    app.dependency_overrides[pull_requests.get_service] = lambda: service
    yield service
    app.dependency_overrides.pop(pull_requests.get_service, None)


def test_comment_route_rejects_oversized_body_before_service(
    authed_client: tuple[TestClient, AsyncMock], pr_service: MagicMock
) -> None:
    client, db = authed_client
    response = client.post(
        f"/api/v1/projects/{PROJECT_ID}/pull-requests/1/comments",
        json={"body": "x" * (MAX_TEXT_BODY_LENGTH + 1)},
    )
    assert response.status_code == 422
    pr_service.create_comment.assert_not_awaited()
    db.commit.assert_not_awaited()
