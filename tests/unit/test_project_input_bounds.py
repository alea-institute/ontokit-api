"""Project request bodies that reach bounded columns answer 422, not a database error."""

from __future__ import annotations

import json
from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from ontokit.api.routes.projects import get_service
from ontokit.main import app
from ontokit.schemas.project import (
    MAX_LABEL_PREFERENCES_JSON_LENGTH,
    MAX_MEMBER_USER_ID_LENGTH,
    MemberCreate,
    ProjectUpdate,
)

PROJECT_ID = "12345678-1234-5678-1234-567812345678"


def _prefs_with_json_length(length: int) -> list[str]:
    """A one-item list whose ``json.dumps`` form is exactly ``length`` characters."""
    prefs = ["x" * (length - len('[""]'))]
    assert len(json.dumps(prefs)) == length
    return prefs


def test_label_preferences_accept_json_at_column_length() -> None:
    prefs = _prefs_with_json_length(MAX_LABEL_PREFERENCES_JSON_LENGTH)
    assert ProjectUpdate(label_preferences=prefs).label_preferences == prefs


def test_label_preferences_reject_json_over_column_length() -> None:
    with pytest.raises(ValidationError, match="label_preferences is too long"):
        ProjectUpdate(
            label_preferences=_prefs_with_json_length(MAX_LABEL_PREFERENCES_JSON_LENGTH + 1)
        )


def test_label_preferences_bound_counts_json_escapes() -> None:
    # json.dumps escapes non-ASCII as \\uXXXX (six characters), as the service stores it.
    prefs = ["é" * 334]
    assert len(json.dumps(prefs)) == 2008
    with pytest.raises(ValidationError):
        ProjectUpdate(label_preferences=prefs)


@pytest.mark.parametrize("prefs", [None, [], ["rdfs:label@en", "skos:prefLabel"]])
def test_label_preferences_ordinary_values_pass(prefs: list[str] | None) -> None:
    assert ProjectUpdate(label_preferences=prefs).label_preferences == prefs


def test_member_user_id_bounds() -> None:
    assert MemberCreate(user_id="u" * MAX_MEMBER_USER_ID_LENGTH).user_id
    for bad in ("", "u" * (MAX_MEMBER_USER_ID_LENGTH + 1)):
        with pytest.raises(ValidationError):
            MemberCreate(user_id=bad)


@pytest.fixture
def project_service() -> Iterator[MagicMock]:
    service = MagicMock()
    service.update = AsyncMock()
    service.add_member = AsyncMock()
    app.dependency_overrides[get_service] = lambda: service
    yield service
    app.dependency_overrides.pop(get_service, None)


def test_patch_project_rejects_oversized_label_preferences(
    authed_client: tuple[TestClient, AsyncMock], project_service: MagicMock
) -> None:
    client, db = authed_client
    response = client.patch(
        f"/api/v1/projects/{PROJECT_ID}",
        json={"label_preferences": ["rdfs:label@en"] * 200},
    )
    assert response.status_code == 422
    assert "label_preferences is too long" in response.text
    project_service.update.assert_not_awaited()
    db.commit.assert_not_awaited()


@pytest.mark.parametrize("user_id", ["", "u" * 256])
def test_add_member_rejects_user_id_outside_column(
    authed_client: tuple[TestClient, AsyncMock], project_service: MagicMock, user_id: str
) -> None:
    client, db = authed_client
    response = client.post(
        f"/api/v1/projects/{PROJECT_ID}/members",
        json={"user_id": user_id, "role": "editor"},
    )
    assert response.status_code == 422
    project_service.add_member.assert_not_awaited()
    db.commit.assert_not_awaited()
