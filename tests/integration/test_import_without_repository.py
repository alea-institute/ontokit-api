"""PostgreSQL and git proofs that a project without a repository is never left behind."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService, BareOntologyRepository
from ontokit.models.project import Project
from ontokit.services.project_service import ProjectService
from ontokit.services.storage import StorageService

ONTOLOGY = b"<http://example.test/o> a <http://www.w3.org/2002/07/owl#Ontology> .\n"


async def _create(
    db: AsyncSession, git: BareGitRepositoryService, storage: AsyncMock, source: str, owner: str
) -> None:
    service = ProjectService(db, git)
    user = CurrentUser(id=owner, name="Owner", email="owner@example.test")
    with patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)):
        if source == "upload":
            await service.create_from_import(ONTOLOGY, "o.ttl", True, user, storage)
        else:
            with patch.object(git, "clone_from_github", side_effect=OSError("clone")):
                await service.create_from_github(
                    file_content=ONTOLOGY,
                    filename="o.ttl",
                    repo_owner="example",
                    repo_name="ontology",
                    ontology_file_path="src/o.ttl",
                    default_branch="main",
                    is_public=True,
                    owner=user,
                    storage=storage,
                    github_token="",
                )


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["upload", "github"])
async def test_failed_repository_leaves_nothing_and_a_retry_works(
    real_db_session: AsyncSession, tmp_path: Path, source: str
) -> None:
    db, owner = real_db_session, f"owner-{uuid4().hex}"
    git = BareGitRepositoryService(str(tmp_path))
    storage = AsyncMock(spec=StorageService)
    storage.upload_file.return_value = "bucket/projects/x/ontology.ttl"
    owned = select(Project.id).where(Project.owner_id == owner)
    write = BareOntologyRepository.write_file

    def disk_full(self: BareOntologyRepository, *_args: object, **_kwargs: object) -> None:
        # The repository folder exists by the time its first commit fails.
        self.repo  # noqa: B018
        raise OSError("No space left on device")

    try:
        with (
            patch.object(BareOntologyRepository, "write_file", disk_full),
            pytest.raises(HTTPException) as refused,
        ):
            await _create(db, git, storage, source, owner)

        assert refused.value.status_code == 503
        assert "space" not in refused.value.detail
        assert (await db.scalars(owned)).all() == []
        assert list(tmp_path.iterdir()) == []
        storage.delete_file.assert_awaited_once_with(storage.upload_file.await_args.args[0])

        assert BareOntologyRepository.write_file is write
        await _create(db, git, storage, source, owner)
        (project_id,) = (await db.scalars(owned)).all()
        assert git.repository_exists(project_id)
    finally:
        await db.rollback()
        await db.execute(delete(Project).where(Project.owner_id == owner))
        await db.commit()
