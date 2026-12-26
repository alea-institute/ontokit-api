"""The consistency check reads a storage-only project under its object name."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from ontokit.services.storage import StorageError
from ontokit.worker import run_consistency_check_task

SOURCE = b"@prefix owl: <http://www.w3.org/2002/07/owl#> .\n<http://example.org/A> a owl:Class .\n"


class BucketStorage:
    """Object storage with one object, addressed without its bucket as in MinIO."""

    bucket = "ontokit"

    async def download_file(self, object_name: str) -> bytes:
        if object_name != "projects/one/ontology.ttl":
            raise StorageError(f"Failed to download file: no such key {object_name}")
        return SOURCE


@pytest.mark.parametrize(
    "stored_path", ["ontokit/projects/one/ontology.ttl", "projects/one/ontology.ttl"]
)
async def test_project_without_git_repository_is_checked(stored_path: str) -> None:
    project = MagicMock(source_file_path=stored_path, github_integration=None)
    project.git_ontology_path = None
    found = MagicMock()
    found.scalar_one_or_none.return_value = project
    ctx: dict[str, Any] = {"db": AsyncMock(), "redis": AsyncMock()}
    ctx["db"].execute.return_value = found
    git = MagicMock()
    git.repository_exists.return_value = False

    with (
        patch("ontokit.worker.BareGitRepositoryService", return_value=git),
        patch("ontokit.worker.get_storage_service", return_value=BucketStorage()),
    ):
        result = await run_consistency_check_task(ctx, str(uuid4()), "main", "job")

    assert result["status"] == "completed"
