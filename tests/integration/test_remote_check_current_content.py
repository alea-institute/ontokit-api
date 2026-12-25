"""PostgreSQL and git proof that a remote check compares the current ontology."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project
from ontokit.models.pull_request import GitHubIntegration
from ontokit.models.remote_sync import RemoteSyncConfig
from ontokit.worker import run_remote_check_task

IMPORTED = b"# as imported\n"
EDITED = b"# edited since\n"
PATH = "source/terms.ttl"


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    real_db_session.add(
        Project(
            id=result,
            name="Remote compare",
            owner_id="owner",
            source_file_path=f"ontokit/projects/{result}/ontology.ttl",
        )
    )
    await real_db_session.flush()
    real_db_session.add_all(
        [
            GitHubIntegration(
                project_id=result, repo_owner="org", repo_name="repo", ontology_file_path=PATH
            ),
            RemoteSyncConfig(project_id=result, repo_owner="org", repo_name="repo", file_path=PATH),
        ]
    )
    await real_db_session.commit()
    try:
        yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == result))
        await real_db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(("remote", "has_changes"), [(EDITED, False), (IMPORTED, True)])
async def test_check_compares_the_default_branch(
    real_db_session: AsyncSession,
    project_id: UUID,
    tmp_path: Path,
    remote: bytes,
    has_changes: bool,
) -> None:
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, IMPORTED, PATH)
    git.commit_changes(project_id, EDITED, PATH, "Edit", branch_name="main")
    storage = MagicMock(bucket="ontokit", download_file=AsyncMock(return_value=IMPORTED))
    github = MagicMock(get_file_content=AsyncMock(return_value=remote))
    # The worker starts with a session that holds none of these rows.
    real_db_session.expunge_all()

    with (
        patch("ontokit.worker.BareGitRepositoryService", return_value=git),
        patch("ontokit.worker.get_storage_service", return_value=storage),
        patch("ontokit.services.github_service.get_github_service", return_value=github),
        patch(
            "ontokit.services.mirror_credential.resolve_mirror_credential",
            AsyncMock(return_value="synthetic"),
        ),
    ):
        result = await run_remote_check_task(
            {"db": real_db_session, "redis": AsyncMock()}, str(project_id)
        )

    assert result["has_changes"] is has_changes
