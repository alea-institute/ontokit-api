"""A pull request without a target goes to the project's own default branch."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pygit2
import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.schemas.pull_request import PRCreate
from ontokit.services.pull_request_service import PullRequestService

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test", roles=[])
TURTLE = b"<urn:test> a <http://www.w3.org/2002/07/owl#Ontology> .\n"


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    project = Project(id=result, name="Trunk", owner_id="owner", source_file_path="p/o.ttl")
    project.members = [ProjectMember(user_id="owner", role="owner")]
    real_db_session.add(project)
    await real_db_session.commit()
    yield result
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == result))
    await real_db_session.commit()


@pytest.fixture
def git(project_id: UUID, tmp_path: Path) -> BareGitRepositoryService:
    """Create a repository whose default branch is trunk, as an imported one may be."""
    service = BareGitRepositoryService(str(tmp_path))
    service.initialize_repository(project_id, TURTLE, "o.ttl")
    repo = service.get_repository(project_id).repo
    assert isinstance(repo, pygit2.Repository)
    head = repo.branches["main"].target
    for name in ("trunk", "work"):
        repo.branches.local.create(name, repo[head])
    repo.set_head("refs/heads/trunk")
    return service


@pytest.mark.asyncio
@pytest.mark.parametrize("with_main", [True, False], ids=["main-exists-too", "no-main"])
async def test_target_defaults_to_the_projects_branch(
    real_db_session: AsyncSession, project_id: UUID, git: BareGitRepositoryService, with_main: bool
) -> None:
    if not with_main:
        git.delete_branch(project_id, "main", force=True)
    service = PullRequestService(real_db_session, git)

    with patch.object(service, "_sync_pull_request_to_github", AsyncMock()):
        created = await service.create_pull_request(
            project_id, PRCreate(title="Work", source_branch="work"), OWNER
        )

    assert created.target_branch == "trunk"


@pytest.mark.asyncio
async def test_default_branch_cannot_target_itself(
    real_db_session: AsyncSession, project_id: UUID, git: BareGitRepositoryService
) -> None:
    service = PullRequestService(real_db_session, git)

    with pytest.raises(HTTPException) as refused:
        await service.create_pull_request(
            project_id, PRCreate(title="Loop", source_branch="trunk"), OWNER
        )

    assert (refused.value.status_code, refused.value.detail) == (
        400,
        "Source and target branches must be different",
    )
