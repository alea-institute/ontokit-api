"""Proofs that a suggestion merged on GitHub ends as accepted once its edit is here.

PostgreSQL, git, the webhook handler, and the sync are real. A bare repository on disk
stands in for GitHub, so nothing reaches the network.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pygit2
import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit import worker
from ontokit.core.auth import CurrentUser
from ontokit.core.config import settings
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.notification import Notification
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import GitHubIntegration, PullRequest
from ontokit.models.suggestion_outcome import SuggestionOutcome
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.services import mirror_credential, suggestion_service
from ontokit.services.demo_target_authorizer import integration_target_load
from ontokit.services.pull_request_service import PullRequestService
from ontokit.services.suggestion_service import SuggestionService

pytestmark = pytest.mark.integration

BASE = b"<http://example.test/A> a <http://www.w3.org/2002/07/owl#Class> .\n"
EDIT = BASE + b"<http://example.test/B> a <http://www.w3.org/2002/07/owl#Class> .\n"
MORE = EDIT + b"<http://example.test/C> a <http://www.w3.org/2002/07/owl#Class> .\n"

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")


class Case:
    def __init__(self, db: AsyncSession, root: Path) -> None:
        self.db, self.git = db, BareGitRepositoryService(str(root / "repos"))
        self.project_id, self.branch = uuid4(), f"suggest/{uuid4().hex[:8]}"
        self.git.initialize_repository(self.project_id, BASE, "ontology.ttl")
        self.git.create_branch(self.project_id, self.branch, "main")
        self.save(EDIT)
        self.local = self.git.get_repository(self.project_id).repo
        self.github = pygit2.init_repository(str(root / "github.git"), bare=True)
        self.local.remotes.create("origin", str(root / "github.git"))
        self.local.remotes["origin"].push(
            ["refs/heads/main", f"refs/heads/{self.branch}:refs/heads/{self.branch}"]
        )

    def save(self, content: bytes) -> None:
        self.git.commit_changes(
            self.project_id, content, "ontology.ttl", "Edit", branch_name=self.branch
        )

    async def submit(self) -> None:
        self.db.add(Project(id=self.project_id, name="Mirror", owner_id="owner"))
        await self.db.flush()
        pr = PullRequest(
            id=uuid4(),
            project_id=self.project_id,
            pr_number=1,
            title="Suggestion",
            source_branch=self.branch,
            target_branch="main",
            author_id="writer",
            status="open",
            github_pr_number=42,
        )
        self.db.add_all(
            [
                pr,
                ProjectMember(project_id=self.project_id, user_id="owner", role="owner"),
                GitHubIntegration(
                    project_id=self.project_id,
                    repo_owner="org",
                    repo_name="repo",
                    default_branch="main",
                    sync_enabled=True,
                ),
            ]
        )
        await self.db.flush()
        self.db.add(
            SuggestionSession(
                project_id=self.project_id,
                user_id="writer",
                session_id=f"s-{self.project_id.hex}",
                branch=self.branch,
                beacon_token="synthetic-test-token",
                changes_count=1,
                status="submitted",
                pr_id=pr.id,
                pr_number=1,
            )
        )
        await self.db.commit()

    def merge_on_github(self, *, squash: bool = False) -> dict[str, object]:
        """Merge the suggestion in GitHub's repository and return its webhook payload."""
        head = self.github.references[f"refs/heads/{self.branch}"].peel(pygit2.Commit)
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
        await PullRequestService(self.db, self.git).handle_github_pr_webhook(
            self.project_id, "closed", payload
        )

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

    async def approve(self) -> None:
        await self.db.rollback()
        self.db.expire_all()
        pull_requests = PullRequestService(self.db, self.git)
        with patch.object(
            suggestion_service, "get_pull_request_service", lambda _db: pull_requests
        ):
            await SuggestionService(self.db, self.git).approve(
                self.project_id, f"s-{self.project_id.hex}", OWNER
            )

    def ontology(self) -> bytes:
        return self.git.get_file_from_branch(self.project_id, "main", "ontology.ttl")

    async def state(self) -> tuple[str, str]:
        await self.db.rollback()
        row = (
            await self.db.execute(
                select(SuggestionSession.status, PullRequest.status)
                .join(PullRequest, PullRequest.id == SuggestionSession.pr_id)
                .where(SuggestionSession.project_id == self.project_id)
            )
        ).one()
        return row[0], row[1]

    async def outcomes(self) -> list[tuple[str, str | None]]:
        rows = await self.db.execute(
            select(SuggestionOutcome.outcome, SuggestionOutcome.decided_by).where(
                SuggestionOutcome.project_id == self.project_id
            )
        )
        return [(row[0], row[1]) for row in rows]

    async def told(self) -> list[tuple[str, str]]:
        rows = await self.db.execute(
            select(Notification.user_id, Notification.type).where(
                Notification.project_id == self.project_id
            )
        )
        return [(row[0], row[1]) for row in rows]


@pytest_asyncio.fixture
async def case(
    real_db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Case]:
    monkeypatch.setattr(settings, "github_mirror_outbound_only", False)
    monkeypatch.setattr(
        mirror_credential, "resolve_mirror_credential", AsyncMock(return_value="local-token")
    )
    result = Case(real_db_session, tmp_path)
    await result.submit()
    yield result
    await real_db_session.rollback()
    for table in (Notification, Project):
        column = Notification.project_id if table is Notification else Project.id
        await real_db_session.execute(delete(table).where(column == result.project_id))
    await real_db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("squash", [False, True])
@pytest.mark.parametrize("webhook_first", [True, False])
async def test_landed_merge_accepts_the_suggestion(
    case: Case, squash: bool, webhook_first: bool
) -> None:
    payload = case.merge_on_github(squash=squash)

    if webhook_first:
        await case.webhook(payload)
        # GitHub has the edit, but this repository does not yet.
        assert await case.state() == ("submitted", "merged")
        await case.sync()
    else:
        await case.sync()
        await case.webhook(payload)

    assert await case.state() == ("merged", "merged")
    outcomes = await case.outcomes()
    # Without the webhook, the sync cannot name the person who merged.
    known = webhook_first or squash
    assert outcomes == [("accepted", "github:octocat" if known else "github")]
    assert await case.told() == [("writer", "suggestion_approved")]


@pytest.mark.asyncio
async def test_repeated_events_record_one_outcome(case: Case) -> None:
    payload = case.merge_on_github()
    for _ in range(2):
        await case.webhook(payload)
        await case.sync()

    assert await case.outcomes() == [("accepted", "github:octocat")]
    assert len(await case.told()) == 1


@pytest.mark.asyncio
async def test_outbound_only_mirror_leaves_the_suggestion_open(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "github_mirror_outbound_only", True)

    await case.webhook(case.merge_on_github())
    await case.sync()

    assert await case.state() == ("submitted", "merged")
    assert await case.outcomes() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("squash", [False, True])
async def test_edits_github_never_saw_keep_the_suggestion_open(case: Case, squash: bool) -> None:
    payload = case.merge_on_github(squash=squash)
    case.save(MORE)

    await case.webhook(payload)
    await case.sync()

    assert (await case.state())[0] == "submitted"
    assert await case.outcomes() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("squash", [False, True])
async def test_approving_an_unlanded_merge_brings_the_edit_in(
    case: Case, monkeypatch: pytest.MonkeyPatch, squash: bool
) -> None:
    monkeypatch.setattr(settings, "github_mirror_outbound_only", True)
    await case.webhook(case.merge_on_github(squash=squash))
    assert case.ontology() == BASE

    await case.approve()

    assert case.ontology() == EDIT
    assert await case.state() == ("merged", "merged")
    assert await case.outcomes() == [("accepted", "owner")]


@pytest.mark.asyncio
async def test_approving_a_landed_merge_does_not_merge_twice(case: Case) -> None:
    await case.webhook(case.merge_on_github())
    # The edit arrives, but the sync stops before it resolves the suggestion.
    with patch.object(SuggestionService, "finish_landed_suggestions", AsyncMock()):
        await case.sync()
    before = case.git.get_repository(case.project_id).get_branch_commit_hash("main")

    await case.approve()

    assert case.git.get_repository(case.project_id).get_branch_commit_hash("main") == before
    assert await case.outcomes() == [("accepted", "owner")]


@pytest.mark.asyncio
async def test_conflict_leaves_an_unlanded_merge_open_for_review(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "github_mirror_outbound_only", True)
    await case.webhook(case.merge_on_github())
    other = BASE + b"<http://example.test/Z> a <http://www.w3.org/2002/07/owl#Class> .\n"
    case.git.commit_changes(case.project_id, other, "ontology.ttl", "Edit", branch_name="main")

    with pytest.raises(HTTPException) as refused:
        await case.approve()

    assert refused.value.status_code == 409
    assert await case.state() == ("submitted", "open")
    assert await case.outcomes() == []


@pytest.mark.asyncio
async def test_sync_that_overtakes_an_approval_leaves_one_outcome(case: Case) -> None:
    """The approval finds the merge unrecorded, then the sync records it first."""
    await case.webhook(case.merge_on_github())
    with patch.object(SuggestionService, "finish_landed_suggestions", AsyncMock()):
        await case.sync()
    look = SuggestionService._reopen_unlanded_merge
    sessions = async_sessionmaker(case.db.bind, expire_on_commit=False)

    async def overtaken(
        service: SuggestionService, session: SuggestionSession, pr: PullRequest
    ) -> bool:
        reopened = await look(service, session, pr)
        async with sessions() as other:
            assert await SuggestionService(other, case.git).finish_landed_suggestions(
                case.project_id, "main"
            )
        return reopened

    with (
        patch.object(SuggestionService, "_reopen_unlanded_merge", overtaken),
        pytest.raises(HTTPException) as refused,
    ):
        await case.approve()

    assert (refused.value.status_code, refused.value.detail) == (
        400,
        "Session is merged, cannot approve",
    )
    assert await case.outcomes() == [("accepted", "github:octocat")]
    assert len(await case.told()) == 1


@pytest.mark.asyncio
async def test_approval_whose_merge_another_reviewer_recorded_still_succeeds(case: Case) -> None:
    """The second approval sees the first one's merge before the first records it."""
    other_reviewer = CurrentUser(id="second", name="Second", email="second@example.test")
    case.db.add(ProjectMember(project_id=case.project_id, user_id="second", role="editor"))
    await case.db.commit()
    merge = PullRequestService._merge_pull_request_for_suggestion
    sessions = async_sessionmaker(case.db.bind, expire_on_commit=False)

    async def overtaken(service: PullRequestService, *args: Any, **kwargs: Any) -> Any:
        response = await merge(service, *args, **kwargs)
        async with sessions() as other:
            await SuggestionService(other, case.git).approve(
                case.project_id, f"s-{case.project_id.hex}", other_reviewer
            )
        return response

    with patch.object(PullRequestService, "_merge_pull_request_for_suggestion", overtaken):
        await case.approve()

    assert await case.state() == ("merged", "merged")
    assert await case.outcomes() == [("accepted", "second")]
    assert [kind for _, kind in await case.told()].count("suggestion_approved") == 1


@pytest.mark.asyncio
async def test_approval_never_reopens_a_suggestion_rejected_meanwhile(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "github_mirror_outbound_only", True)
    await case.webhook(case.merge_on_github())
    landed = SuggestionService._work_landed
    sessions = async_sessionmaker(case.db.bind, expire_on_commit=False)
    looks = 0

    def rejected_after_the_first_look(*args: Any) -> bool:
        nonlocal looks
        looks += 1
        return landed(*args)

    refresh = AsyncSession.refresh

    async def refresh_after_rejection(db: AsyncSession, row: object, **kwargs: Any) -> None:
        # The first look at git happens before the approval waits for the branch.
        if looks == 1:
            async with sessions() as other:
                await other.execute(
                    update(SuggestionSession)
                    .where(SuggestionSession.project_id == case.project_id)
                    .values(status="rejected")
                )
                await other.commit()
        await refresh(db, row, **kwargs)

    with (
        patch.object(SuggestionService, "_work_landed", rejected_after_the_first_look),
        patch.object(AsyncSession, "refresh", refresh_after_rejection),
        pytest.raises(HTTPException) as refused,
    ):
        await case.approve()

    assert refused.value.status_code == 400
    assert await case.state() == ("rejected", "merged")
    assert case.ontology() == BASE


@pytest.mark.asyncio
async def test_approval_closes_what_another_approval_reopened(case: Case) -> None:
    """One approval reopens the pull request just before the sync brings the work in."""
    await case.webhook(case.merge_on_github())
    with patch.object(SuggestionService, "finish_landed_suggestions", AsyncMock()):
        await case.sync()
    look = SuggestionService._reopen_unlanded_merge
    sessions = async_sessionmaker(case.db.bind, expire_on_commit=False)

    async def reopened_by_another(
        service: SuggestionService, session: SuggestionSession, pr: PullRequest
    ) -> bool:
        reopened = await look(service, session, pr)
        async with sessions() as other:
            await other.execute(
                update(PullRequest)
                .where(PullRequest.id == pr.id)
                .values(status="open", merged_at=None, merged_by=None, merge_commit_hash=None)
            )
            await other.commit()
        return reopened

    with patch.object(SuggestionService, "_reopen_unlanded_merge", reopened_by_another):
        await case.approve()

    assert await case.state() == ("merged", "merged")
    assert await case.outcomes() == [("accepted", "owner")]
