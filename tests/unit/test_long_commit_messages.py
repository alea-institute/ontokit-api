"""A long commit message must not break the pages that list commits and branches.

Merges accept messages up to ``MAX_TEXT_BODY_LENGTH`` characters, and cloned
repositories carry whatever their authors wrote.
"""

from __future__ import annotations

import uuid
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from ontokit.api.routes.projects import get_git, get_service
from ontokit.core.limits import MAX_TEXT_BODY_LENGTH
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.main import app
from ontokit.schemas.project import ProjectResponse
from ontokit.schemas.pull_request import PRMergeRequest
from ontokit.services.project_service import ProjectService

PROJECT_ID = uuid.uuid4()
LONG_NAME = "N" * 300
LONG_MESSAGE = "m" * MAX_TEXT_BODY_LENGTH


def _content(label: str) -> bytes:
    return (
        "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
        f'<http://example.org/o> a owl:Ontology ; owl:versionInfo "{label}" .\n'
    ).encode()


@pytest.fixture
def merged_history(tmp_path: Path) -> Generator[None, None, None]:
    """Serve a real repository whose head merge uses the longest accepted message."""
    message = PRMergeRequest(merge_message=LONG_MESSAGE).merge_message
    assert message is not None

    git = BareGitRepositoryService(base_path=str(tmp_path))
    git.initialize_repository(PROJECT_ID, _content("1"), "ontology.ttl")
    git.create_branch(PROJECT_ID, "work", "main")
    git.commit_changes(
        PROJECT_ID,
        _content("2"),
        "ontology.ttl",
        "Edit",
        author_name=LONG_NAME,
        author_email="editor@example.org",
        branch_name="work",
    )
    merge = git.merge_branch(PROJECT_ID, source="work", target="main", message=message)
    assert merge.success

    service = AsyncMock(spec=ProjectService)
    service.get = AsyncMock(
        return_value=ProjectResponse(
            id=PROJECT_ID,
            name="Project",
            is_public=True,
            owner_id="test-user-id",
            created_at=datetime.now(UTC),
            member_count=1,
            user_role="owner",
        )
    )
    service.get_branch_preference = AsyncMock(return_value=None)
    app.dependency_overrides[get_service] = lambda: service
    app.dependency_overrides[get_git] = lambda: git
    try:
        yield
    finally:
        app.dependency_overrides.pop(get_service, None)
        app.dependency_overrides.pop(get_git, None)


@pytest.mark.usefixtures("merged_history")
def test_revision_history_lists_a_longest_accepted_merge_message(
    authed_client: tuple[TestClient, AsyncMock],
) -> None:
    client, _ = authed_client

    response = client.get(f"/api/v1/projects/{PROJECT_ID}/revisions")

    assert response.status_code == 200
    commits = response.json()["commits"]
    assert LONG_MESSAGE in {commit["message"].strip() for commit in commits}
    assert LONG_NAME in {commit["author_name"] for commit in commits}


@pytest.mark.usefixtures("merged_history")
def test_branch_list_shows_a_longest_accepted_merge_message(
    authed_client: tuple[TestClient, AsyncMock],
) -> None:
    client, db = authed_client
    rows = MagicMock()
    rows.scalar_one_or_none.return_value = None
    rows.scalars.return_value.all.return_value = []
    rows.all.return_value = []
    db.execute = AsyncMock(return_value=rows)

    response = client.get(f"/api/v1/projects/{PROJECT_ID}/branches")

    assert response.status_code == 200
    messages = {item["name"]: item["commit_message"] for item in response.json()["items"]}
    assert messages["main"].strip() == LONG_MESSAGE
