"""PostgreSQL and git proofs that normalization works on the ontology as it is now."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project
from ontokit.models.pull_request import GitHubIntegration
from ontokit.services.normalization_service import NormalizationService
from ontokit.services.storage import StorageError

IMPORTED = b"""@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix unused: <urn:unused#> .
<urn:onto> a owl:Ontology .
"""
EDITED = IMPORTED + b"<urn:added-later> a owl:Class .\n"


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    real_db_session.add(
        Project(
            id=result,
            name="Normalize",
            owner_id="owner",
            source_file_path=f"ontokit/projects/{result}/ontology.ttl",
        )
    )
    await real_db_session.commit()
    try:
        yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == result))
        await real_db_session.commit()


async def _setup(
    session: AsyncSession, project_id: UUID, tmp_path: Path, git_path: str = "ontology.ttl"
) -> tuple[NormalizationService, Project]:
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, IMPORTED, git_path)
    git.commit_changes(project_id, EDITED, git_path, "Add a class", branch_name="main")
    storage = MagicMock()
    storage.download_file = AsyncMock(return_value=IMPORTED)
    storage.upload_file = AsyncMock()
    # A background job loads the project like this, without its relationships.
    session.expunge_all()
    project = (await session.execute(select(Project).where(Project.id == project_id))).scalar_one()
    return NormalizationService(session, storage, git), project


@pytest.mark.asyncio
async def test_normalizing_keeps_later_edits(
    real_db_session: AsyncSession, project_id: UUID, tmp_path: Path
) -> None:
    service, project = await _setup(real_db_session, project_id, tmp_path)

    run, _, _ = await service.run_normalization(project)

    assert run.commit_hash is not None
    result = service.git_service.get_file_from_branch(project_id, "main", "ontology.ttl")
    assert b"added-later" in result
    service.storage.upload_file.assert_awaited_once_with(  # type: ignore[attr-defined]
        f"projects/{project_id}/ontology.ttl", result, "text/turtle"
    )


@pytest.mark.asyncio
async def test_preview_shows_the_current_ontology(
    real_db_session: AsyncSession, project_id: UUID, tmp_path: Path
) -> None:
    service, project = await _setup(real_db_session, project_id, tmp_path)

    _, original, normalized = await service.run_normalization(project, dry_run=True)
    status = await service.check_normalization_status(project)

    assert original == EDITED.decode()
    assert normalized is not None and "added-later" in normalized
    assert status["report"]["original_size_bytes"] == len(EDITED)


@pytest.mark.asyncio
async def test_normalizing_updates_the_file_that_the_project_uses(
    real_db_session: AsyncSession, project_id: UUID, tmp_path: Path
) -> None:
    """A project from GitHub can keep its ontology under another path."""
    real_db_session.add(
        GitHubIntegration(
            project_id=project_id,
            repo_owner="owner",
            repo_name="repo",
            ontology_file_path="source/terms.ttl",
        )
    )
    await real_db_session.commit()
    service, project = await _setup(real_db_session, project_id, tmp_path, "source/terms.ttl")

    await service.run_normalization(project)

    git = service.git_service
    assert b"unused" not in git.get_file_from_branch(project_id, "main", "source/terms.ttl")
    with pytest.raises((KeyError, ValueError)):
        git.get_file_from_branch(project_id, "main", "ontology.ttl")


@pytest.mark.asyncio
async def test_a_failed_copy_does_not_hide_the_commit(
    real_db_session: AsyncSession, project_id: UUID, tmp_path: Path
) -> None:
    service, project = await _setup(real_db_session, project_id, tmp_path)
    service.storage.upload_file = AsyncMock(  # type: ignore[method-assign]
        side_effect=StorageError("offline")
    )

    run, _, _ = await service.run_normalization(project)

    head = service.git_service.get_repository(project_id).get_branch_commit_hash("main")
    assert run.commit_hash == head
