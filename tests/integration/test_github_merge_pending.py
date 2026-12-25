"""A pull request that only GitHub merged stays available to merge here.

PostgreSQL, git, the webhook handler, and the sync are real. A bare repository on disk
stands in for GitHub, so nothing reaches the network.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pygit2
import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit import worker
from ontokit.core.auth import CurrentUser
from ontokit.core.config import settings
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import GitHubIntegration, PullRequest, PullRequestReview
from ontokit.schemas.pull_request import PRMergeRequest, PRResponse
from ontokit.services import mirror_credential
from ontokit.services.demo_target_authorizer import integration_target_load
from ontokit.services.pull_request_service import PullRequestService

pytestmark = pytest.mark.integration

BASE = b"<http://example.test/A> a <http://www.w3.org/2002/07/owl#Class> .\n"
EDIT = BASE + b"<http://example.test/B> a <http://www.w3.org/2002/07/owl#Class> .\n"
OWNER = CurrentUser(id="owner", name="Owner")


class Case:
    def __init__(self, db: AsyncSession, root: Path) -> None:
        self.db, self.git = db, BareGitRepositoryService(str(root / "repos"))
        self.project_id = uuid4()
        self.git.initialize_repository(self.project_id, BASE, "ontology.ttl")
        self.git.create_branch(self.project_id, "edit", "main")
        self.git.commit_changes(self.project_id, EDIT, "ontology.ttl", "Edit", branch_name="edit")
        local = self.git.get_repository(self.project_id).repo
        self.github = pygit2.init_repository(str(root / "github.git"), bare=True)
        local.remotes.create("origin", str(root / "github.git"))
        local.remotes["origin"].push(["refs/heads/main", "refs/heads/edit"])
        self.service = PullRequestService(db, self.git)

    async def create(self, approvals: int) -> None:
        self.db.add(
            Project(
                id=self.project_id,
                name="Mirror",
                owner_id="owner",
                pr_approval_required=approvals,
            )
        )
        await self.db.flush()
        self.db.add_all(
            [
                ProjectMember(project_id=self.project_id, user_id="owner", role="owner"),
                GitHubIntegration(
                    project_id=self.project_id,
                    repo_owner="org",
                    repo_name="repo",
                    default_branch="main",
                    sync_enabled=True,
                ),
                PullRequest(
                    project_id=self.project_id,
                    pr_number=1,
                    title="Edit",
                    source_branch="edit",
                    target_branch="main",
                    author_id="writer",
                    author_name="Writer",
                    status="open",
                    github_pr_number=42,
                ),
            ]
        )
        await self.db.commit()

    def merge_on_github(self, *, squash: bool = False) -> dict[str, object]:
        """Merge in GitHub's repository and return its webhook payload."""
        head = self.github.references["refs/heads/edit"].peel(pygit2.Commit)
        base = self.github.references["refs/heads/main"].peel(pygit2.Commit)
        author = pygit2.Signature("Octo Cat", "octo@example.test")
        merge = self.github.create_commit(
            "refs/heads/main",
            author,
            author,
            "Merge on GitHub",
            head.tree.id,
            [base.id] if squash else [base.id, head.id],
        )
        return {
            "number": 42,
            "merged": True,
            "merged_by": {"login": "octocat"},
            "merge_commit_sha": str(merge),
            "head": {"sha": str(head.id)},
        }

    async def webhook(self, payload: dict[str, object]) -> None:
        await self.db.rollback()
        await self.service.handle_github_pr_webhook(self.project_id, "closed", payload)

    async def sync(self) -> None:
        await self.db.rollback()
        integration = await self.db.scalar(
            select(GitHubIntegration)
            .options(integration_target_load())
            .where(GitHubIntegration.project_id == self.project_id)
            .execution_options(populate_existing=True)
        )
        assert integration is not None
        with patch("ontokit.services.github_sync.enqueue_change_history", AsyncMock()):
            await worker.sync_github_integration(self.db, integration, self.git)

    async def merge_here(self) -> None:
        await self.db.rollback()
        self.db.expire_all()
        await self.service.merge_pull_request(self.project_id, 1, PRMergeRequest(), OWNER)

    async def read(self) -> PRResponse:
        await self.db.rollback()
        self.db.expire_all()
        return await self.service.get_pull_request(self.project_id, 1, OWNER)

    def ontology(self) -> bytes:
        return self.git.get_file_from_branch(self.project_id, "main", "ontology.ttl")

    def merges(self) -> int:
        """Count the merge commits on the canonical default branch."""
        repo = self.git.get_repository(self.project_id).repo
        head = repo.references["refs/heads/main"].target
        return sum(len(commit.parents) > 1 for commit in repo.walk(head))


@pytest_asyncio.fixture
async def case(
    real_db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Case]:
    monkeypatch.setattr(
        mirror_credential, "resolve_mirror_credential", AsyncMock(return_value="local-token")
    )
    monkeypatch.setattr(PullRequestService, "_get_github_token", AsyncMock(return_value=None))
    result = Case(real_db_session, tmp_path)
    await result.create(approvals=0)
    yield result
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == result.project_id))
    await real_db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("squash", [False, True], ids=["merge-commit", "squash"])
async def test_merge_that_never_arrived_can_be_made_here_once(case: Case, squash: bool) -> None:
    payload = case.merge_on_github(squash=squash)
    await case.webhook(payload)
    await case.webhook(payload)
    await case.sync()  # Outbound only: GitHub's commits stay out.

    waiting = await case.read()
    assert (waiting.status, waiting.merged_on_github, waiting.can_merge) == ("open", True, True)
    assert waiting.merged_at is None
    assert case.ontology() == BASE

    await case.merge_here()

    merged = await case.read()
    assert (merged.status, merged.merged_on_github, merged.merged_by) == ("merged", False, "owner")
    assert case.ontology() == EDIT
    assert case.merges() == 1
    # GitHub's event may be delivered again, and a second click changes nothing.
    await case.webhook(payload)
    with pytest.raises(HTTPException):
        await case.merge_here()
    assert (await case.read()).merged_by == "owner"
    assert case.merges() == 1


@pytest.mark.asyncio
async def test_merge_on_github_does_not_stand_in_for_approvals(case: Case) -> None:
    await case.db.execute(
        update(Project).where(Project.id == case.project_id).values(pr_approval_required=1)
    )
    await case.db.commit()
    await case.webhook(case.merge_on_github())

    assert (await case.read()).can_merge is False
    with pytest.raises(HTTPException) as refused:
        await case.merge_here()
    assert refused.value.status_code == 400

    pull_request_id = (await case.read()).id
    case.db.add(
        PullRequestReview(
            pull_request_id=pull_request_id, reviewer_id="reviewer", status="approved"
        )
    )
    await case.db.commit()
    await case.merge_here()
    assert case.ontology() == EDIT


@pytest.mark.asyncio
@pytest.mark.parametrize("squash", [False, True], ids=["merge-commit", "squash"])
async def test_sync_that_brings_the_merge_in_settles_it(
    case: Case, squash: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "github_mirror_outbound_only", False)
    await case.webhook(case.merge_on_github(squash=squash))
    assert (await case.read()).status == "open"

    await case.sync()

    pr = await case.read()
    assert (pr.status, pr.merged_on_github, pr.merged_by) == ("merged", False, "github:octocat")
    assert pr.merged_at is not None
    assert case.ontology() == EDIT


@pytest.mark.asyncio
async def test_pull_request_closed_here_stays_closed(case: Case) -> None:
    await case.db.execute(
        update(PullRequest).where(PullRequest.project_id == case.project_id).values(status="closed")
    )
    await case.db.commit()

    await case.webhook(case.merge_on_github())

    pr = await case.read()
    assert (pr.status, pr.merged_on_github) == ("closed", True)


@pytest.mark.asyncio
async def test_older_record_of_a_missing_merge_can_be_reopened(case: Case) -> None:
    """Earlier versions called it merged and stored neither the merger nor a commit."""
    case.merge_on_github()
    await case.db.execute(
        update(PullRequest).where(PullRequest.project_id == case.project_id).values(status="merged")
    )
    await case.db.commit()

    await case.service.reopen_pull_request(case.project_id, 1, OWNER)

    pr = await case.read()
    assert (pr.status, pr.merged_on_github) == ("open", True)
    await case.merge_here()
    assert case.ontology() == EDIT


@pytest.mark.asyncio
async def test_landed_merge_cannot_be_reopened(case: Case) -> None:
    await case.merge_here()
    await case.db.execute(
        update(PullRequest).where(PullRequest.project_id == case.project_id).values(merged_by=None)
    )
    await case.db.commit()

    with pytest.raises(HTTPException) as refused:
        await case.service.reopen_pull_request(case.project_id, 1, OWNER)

    assert refused.value.status_code == 400


@pytest.mark.asyncio
async def test_late_close_does_not_hide_a_merge_that_never_arrived(case: Case) -> None:
    """Someone closes, reopens, and merges on GitHub, and the first event arrives last."""
    await case.webhook(case.merge_on_github())

    await case.webhook({"number": 42, "merged": False})

    pr = await case.read()
    assert (pr.status, pr.merged_on_github, pr.can_merge) == ("open", True, True)
