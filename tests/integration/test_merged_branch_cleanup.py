"""PostgreSQL and git proofs that a merge removes its source branch, whatever its target."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.branch_metadata import BranchMetadata
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import PullRequest
from ontokit.schemas.pull_request import PRMergeRequest
from ontokit.services.pull_request_service import PullRequestService

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
ONTOLOGY = b"<http://example.test/A> a <http://www.w3.org/2002/07/owl#Class> .\n"


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    project = Project(id=uuid4(), name="Cleanup", owner_id=OWNER.id)
    project.members.append(ProjectMember(user_id=OWNER.id, role="owner"))
    identity = project.id
    real_db_session.add(project)
    await real_db_session.commit()
    yield identity
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == identity))
    await real_db_session.commit()


async def _merge(
    db: AsyncSession, git: BareGitRepositoryService, project_id: UUID, source: str, target: str
) -> None:
    db.add(
        PullRequest(
            project_id=project_id,
            pr_number=1,
            title="Feature",
            source_branch=source,
            target_branch=target,
            author_id=OWNER.id,
        )
    )
    db.add(BranchMetadata(project_id=project_id, branch_name=source, created_by_id=OWNER.id))
    await db.commit()
    with patch("ontokit.services.pull_request_service.enqueue_change_history", new=AsyncMock()):
        await PullRequestService(db, git).merge_pull_request(
            project_id, 1, PRMergeRequest(delete_source_branch=True), OWNER
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["main", "release"])
async def test_merge_deletes_its_source_branch(
    real_db_session: AsyncSession, tmp_path: Path, project_id: UUID, target: str
) -> None:
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, ONTOLOGY, "ontology.ttl")
    git.create_branch(project_id, "release", "main")
    git.create_branch(project_id, "feature", "release")
    git.commit_changes(project_id, ONTOLOGY * 2, "ontology.ttl", "Edit", branch_name="feature")
    head = git.get_repository(project_id).get_branch_commit_hash("feature")

    await _merge(real_db_session, git, project_id, "feature", target)

    assert {branch.name for branch in git.list_branches(project_id)} == {"main", "release"}
    assert git.get_repository(project_id).get_merge_base(head, target) == head
    left = await real_db_session.scalars(
        select(BranchMetadata.branch_name).where(BranchMetadata.project_id == project_id)
    )
    assert list(left) == []


@pytest.mark.asyncio
async def test_merging_the_default_branch_keeps_it(
    real_db_session: AsyncSession, tmp_path: Path, project_id: UUID
) -> None:
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, ONTOLOGY, "ontology.ttl")
    git.create_branch(project_id, "release", "main")
    git.commit_changes(project_id, ONTOLOGY * 2, "ontology.ttl", "Edit", branch_name="main")

    await _merge(real_db_session, git, project_id, "main", "release")

    assert {branch.name for branch in git.list_branches(project_id)} == {"main", "release"}
