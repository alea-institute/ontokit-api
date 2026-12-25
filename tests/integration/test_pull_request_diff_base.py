"""Real-git proofs that a pull request shows only its own changes."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import PullRequest
from ontokit.schemas.pull_request import PRMergeRequest
from ontokit.services.pull_request_service import PullRequestService

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
HEADER = "@prefix ex: <https://example.test/> .\n"
MIDDLE = "".join(f"ex:C{index} a ex:Thing .\n" for index in range(12))
FEATURE_LINE = "ex:FromFeature a ex:Thing .\n"
MAIN_LINE = "ex:FromMain a ex:Thing .\n"


@pytest_asyncio.fixture
async def service(
    real_db_session: AsyncSession, tmp_path: Path
) -> AsyncIterator[tuple[PullRequestService, UUID]]:
    """A pull request whose target gained a commit after the branch point."""
    project_id = uuid4()
    git = BareGitRepositoryService(str(tmp_path))

    def write(branch: str, content: str) -> None:
        git.commit_changes(project_id, content.encode(), "ontology.ttl", "Edit", branch_name=branch)

    git.initialize_repository(project_id, (HEADER + MIDDLE).encode(), "ontology.ttl")
    git.create_branch(project_id, "feature", "main")
    write("feature", HEADER + MIDDLE + FEATURE_LINE)
    write("main", HEADER + MAIN_LINE + MIDDLE)
    project = Project(id=project_id, name="Diff base", owner_id=OWNER.id)
    project.members.append(ProjectMember(user_id=OWNER.id, role="owner"))
    real_db_session.add(project)
    await real_db_session.flush()
    real_db_session.add(
        PullRequest(
            project_id=project_id,
            pr_number=1,
            title="Feature",
            source_branch="feature",
            target_branch="main",
            author_id=OWNER.id,
        )
    )
    await real_db_session.commit()
    try:
        yield PullRequestService(real_db_session, git_service=git), project_id
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == project_id))
        await real_db_session.commit()


async def _assert_only_the_feature(service: PullRequestService, project_id: UUID) -> None:
    diff = await service.get_pr_diff(project_id, 1, OWNER)
    commits = await service.get_pr_commits(project_id, 1, OWNER)
    assert commits.total == 1
    assert (diff.total_additions, diff.total_deletions) == (1, 0)
    assert diff.files[0].patch is not None
    assert f"+{FEATURE_LINE}" in diff.files[0].patch
    assert MAIN_LINE not in diff.files[0].patch


@pytest.mark.asyncio
async def test_open_diff_omits_newer_work_on_the_target(
    service: tuple[PullRequestService, UUID],
) -> None:
    await _assert_only_the_feature(*service)


@pytest.mark.asyncio
async def test_merged_diff_matches_the_open_diff(
    service: tuple[PullRequestService, UUID],
) -> None:
    pull_requests, project_id = service
    with patch("ontokit.services.pull_request_service.enqueue_change_history", new=AsyncMock()):
        await pull_requests.merge_pull_request(
            project_id, 1, PRMergeRequest(delete_source_branch=True), OWNER
        )

    await _assert_only_the_feature(pull_requests, project_id)


def test_unrelated_histories_have_no_merge_base(tmp_path: Path) -> None:
    project_id = uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, HEADER.encode(), "ontology.ttl")
    git.commit_changes(
        project_id, MIDDLE.encode(), "ontology.ttl", "Unrelated", branch_name="orphan"
    )

    assert git.get_merge_base(project_id, "main", "orphan") is None
