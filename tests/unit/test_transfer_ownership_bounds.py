"""Ownership transfer targets carry the member user-ID column bounds."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from ontokit.api.routes.projects import get_service
from ontokit.core.auth import get_current_user_with_token
from ontokit.main import app
from ontokit.models.project import Project
from ontokit.schemas.project import MAX_MEMBER_USER_ID_LENGTH, TransferOwnership

PROJECT_ID = "12345678-1234-5678-1234-567812345678"
URL = f"/api/v1/projects/{PROJECT_ID}/transfer-ownership"


def test_accepts_id_at_column_length() -> None:
    owner_id = "u" * MAX_MEMBER_USER_ID_LENGTH
    assert TransferOwnership(new_owner_id=owner_id).new_owner_id == owner_id


@pytest.mark.parametrize("owner_id", ["", "u" * (MAX_MEMBER_USER_ID_LENGTH + 1)])
def test_rejects_id_outside_column(owner_id: str) -> None:
    with pytest.raises(ValidationError):
        TransferOwnership(new_owner_id=owner_id)


def test_bound_matches_owner_column() -> None:
    assert Project.__table__.c.owner_id.type.length == MAX_MEMBER_USER_ID_LENGTH


@pytest.fixture
def project_service() -> Iterator[MagicMock]:
    service = MagicMock()
    service.transfer_ownership = AsyncMock()
    app.dependency_overrides[get_service] = lambda: service
    app.dependency_overrides[get_current_user_with_token] = lambda: (MagicMock(), "token")
    yield service
    app.dependency_overrides.pop(get_service, None)
    app.dependency_overrides.pop(get_current_user_with_token, None)


@pytest.mark.parametrize("owner_id", ["", "u" * (MAX_MEMBER_USER_ID_LENGTH + 1)])
def test_route_rejects_id_outside_column_before_transfer(
    authed_client: tuple[TestClient, AsyncMock], project_service: MagicMock, owner_id: str
) -> None:
    client, db = authed_client
    response = client.post(URL, json={"new_owner_id": owner_id})
    assert response.status_code == 422
    project_service.transfer_ownership.assert_not_awaited()
    db.commit.assert_not_awaited()
