"""A "reopened" event that arrives late never undoes a merge: real PostgreSQL and git."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import GitHubIntegration, PullRequest
from ontokit.schemas.pull_request import PRMergeRequest
from ontokit.services.pull_request_service import PullRequestService

pytestmark = pytest.mark.integration

BASE = b"<http://example.test/A> a <http://www.w3.org/2002/07/owl#Class> .\n"
EDIT = BASE + b"<http://example.test/B> a <http://www.w3.org/2002/07/owl#Class> .\n"
OWNER = CurrentUser(id="owner", name="Owner")


class Case:
    def __init__(self, db: AsyncSession, git: BareGitRepositoryService, project_id: UUID) -> None:
        self.db, self.git, self.project_id = db, git, project_id
        self.service = PullRequestService(db, git)

    async def webhook(self, action: str) -> None:
        await self.db.rollback()
        await self.service.handle_github_pr_webhook(self.project_id, action, {"number": 42})

    async def pull_request(self) -> PullRequest:
        await self.db.rollback()
        pr = await self.db.scalar(
            select(PullRequest)
            .where(PullRequest.project_id == self.project_id)
            .execution_options(populate_existing=True)
        )
        assert pr is not None
        return pr


@pytest_asyncio.fixture
async def case(real_db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[Case]:
    db, project_id = real_db_session, uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, BASE, "ontology.ttl")
    git.create_branch(project_id, "edit", "main")
    git.commit_changes(project_id, EDIT, "ontology.ttl", "Edit", branch_name="edit")
    db.add(Project(id=project_id, name="Reopen", owner_id="owner", pr_approval_required=0))
    await db.flush()
    db.add_all(
        [
            ProjectMember(project_id=project_id, user_id="owner", role="owner"),
            GitHubIntegration(
                project_id=project_id,
                repo_owner="org",
                repo_name="repo",
                default_branch="main",
                sync_enabled=True,
            ),
            PullRequest(
                project_id=project_id,
                pr_number=1,
                title="Edit",
                source_branch="edit",
                target_branch="main",
                author_id="owner",
                status="open",
                github_pr_number=42,
            ),
        ]
    )
    await db.commit()
    yield Case(db, git, project_id)
    await db.rollback()
    await db.execute(delete(Project).where(Project.id == project_id))
    await db.commit()


@pytest.mark.asyncio
async def test_late_reopen_leaves_a_merged_pull_request_merged(case: Case) -> None:
    """Someone reopens on GitHub, then OntoKit merges, and only then does the event arrive."""
    await case.service.merge_pull_request(case.project_id, 1, PRMergeRequest(), OWNER)
    merged = await case.pull_request()
    record = (merged.merged_at, merged.merge_commit_hash)

    await case.webhook("reopened")

    pr = await case.pull_request()
    assert pr.status == "merged"
    assert (pr.merged_at, pr.merge_commit_hash) == record


@pytest.mark.asyncio
async def test_reopen_still_reopens_a_closed_pull_request(case: Case) -> None:
    await case.webhook("closed")
    assert (await case.pull_request()).status == "closed"

    await case.webhook("reopened")

    assert (await case.pull_request()).status == "open"
