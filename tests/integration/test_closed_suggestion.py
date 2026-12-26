"""PostgreSQL and git proofs that a suggestion follows its pull request's close and reopen."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.core.config import settings
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.notification import Notification
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import GitHubIntegration, PullRequest
from ontokit.models.suggestion_outcome import SuggestionOutcome
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.schemas.pull_request import PRMergeRequest
from ontokit.schemas.suggestion import SuggestionRejectRequest, SuggestionRequestChangesRequest
from ontokit.services.pull_request_service import PullRequestService
from ontokit.services.suggestion_service import SuggestionService

ONTOLOGY = b"<http://example.test/A> a <http://www.w3.org/2002/07/owl#Class> .\n"
OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
WRITER = CurrentUser(id="writer", name="Writer", email="writer@example.test")
UNRESOLVED = ["active", "submitted", "auto-submitted", "changes-requested"]


class Case:
    def __init__(self, db: AsyncSession, git: BareGitRepositoryService) -> None:
        self.db, self.git, self.project_id = db, git, uuid4()
        self.branch, self.session_id = f"suggest/{uuid4().hex[:8]}", f"s-{uuid4().hex}"
        self.pull_requests = PullRequestService(db, git)
        self.suggestions = SuggestionService(db, git)

    async def suggest(self, status: str = "submitted") -> None:
        self.git.initialize_repository(self.project_id, ONTOLOGY, "ontology.ttl")
        self.git.create_branch(self.project_id, self.branch, "main")
        self.git.commit_changes(
            self.project_id, ONTOLOGY * 2, "ontology.ttl", "Edit", branch_name=self.branch
        )
        self.db.add(Project(id=self.project_id, name="Close", owner_id="owner"))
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
            github_pr_number=7,
        )
        self.db.add_all(
            [
                pr,
                ProjectMember(project_id=self.project_id, user_id="owner", role="owner"),
                ProjectMember(project_id=self.project_id, user_id="writer", role="suggester"),
            ]
        )
        await self.db.flush()
        self.db.add(
            SuggestionSession(
                project_id=self.project_id,
                user_id="writer",
                session_id=self.session_id,
                branch=self.branch,
                beacon_token="synthetic-test-token",
                changes_count=1,
                status=status,
                reviewer_feedback="Please fix" if status == "changes-requested" else None,
                pr_id=pr.id,
                pr_number=1,
            )
        )
        await self.db.commit()

    async def close(self, user: CurrentUser = OWNER) -> None:
        await self.pull_requests.close_pull_request(self.project_id, 1, user)

    async def reopen(self, user: CurrentUser = OWNER) -> None:
        await self.pull_requests.reopen_pull_request(self.project_id, 1, user)

    async def merge(self) -> None:
        await self.pull_requests.merge_pull_request(self.project_id, 1, PRMergeRequest(), OWNER)

    async def pushed(self, status: str = "synced") -> None:
        """Record a push of this pull request's state to GitHub, made just now."""
        await self.db.execute(
            update(PullRequest)
            .where(PullRequest.project_id == self.project_id)
            .values(github_sync_status=status, github_sync_last_attempted_at=datetime.now(UTC))
        )
        await self.db.commit()

    async def github(self, action: str, sent: timedelta | None = None) -> None:
        """Deliver GitHub's own report of a close or a reopen, sent that long from now."""
        if not await self.db.scalar(
            select(GitHubIntegration.id).where(GitHubIntegration.project_id == self.project_id)
        ):
            self.db.add(
                GitHubIntegration(
                    project_id=self.project_id, repo_owner="example", repo_name="mirror"
                )
            )
            await self.db.commit()
        event: dict[str, object] = {"number": 7}
        if sent is not None:
            event["updated_at"] = (datetime.now(UTC) + sent).strftime("%Y-%m-%dT%H:%M:%SZ")
        await self.pull_requests.handle_github_pr_webhook(self.project_id, action, event)

    async def state(self) -> tuple[str, str]:
        """Return the suggestion's status and its pull request's status."""
        await self.db.rollback()
        row = (
            await self.db.execute(
                select(SuggestionSession.status, PullRequest.status)
                .join(PullRequest, PullRequest.id == SuggestionSession.pr_id)
                .where(SuggestionSession.project_id == self.project_id)
            )
        ).one()
        return row[0], row[1]

    async def queue(self) -> list[str]:
        pending = await self.suggestions.list_pending(self.project_id, OWNER)
        return [item.session_id for item in pending.items]

    async def outcomes(self) -> list[tuple[str, str | None]]:
        rows = await self.db.execute(
            select(SuggestionOutcome.outcome, SuggestionOutcome.decided_by)
            .where(SuggestionOutcome.project_id == self.project_id)
            .order_by(SuggestionOutcome.created_at)
        )
        return [(row[0], row[1]) for row in rows]


@pytest.fixture(autouse=True)
def _no_queue(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(settings, "secret_key", "synthetic-test-secret-not-a-real-key")
    with patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)):
        yield


@pytest_asyncio.fixture
async def case(real_db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[Case]:
    result = Case(real_db_session, BareGitRepositoryService(str(tmp_path)))
    with patch(
        "ontokit.services.suggestion_service.get_pull_request_service",
        return_value=result.pull_requests,
    ):
        yield result
    db = real_db_session
    await db.rollback()
    await db.execute(delete(Notification).where(Notification.project_id == result.project_id))
    await db.execute(delete(Project).where(Project.id == result.project_id))
    await db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", UNRESOLVED)
async def test_reviewers_close_dismisses_the_suggestion(case: Case, status: str) -> None:
    await case.suggest(status)

    await case.close()

    assert await case.state() == ("discarded", "closed")
    assert await case.queue() == []
    assert await case.outcomes() == [("dismissed", "owner")]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", UNRESOLVED)
async def test_contributors_close_withdraws_the_suggestion(case: Case, status: str) -> None:
    await case.suggest(status)

    await case.close(WRITER)

    assert await case.state() == ("discarded", "closed")
    assert await case.queue() == []
    assert await case.outcomes() == []


@pytest.mark.asyncio
async def test_close_on_github_dismisses_the_suggestion_until_it_reopens(case: Case) -> None:
    await case.suggest()

    await case.github("closed")
    assert await case.state() == ("discarded", "closed")
    assert await case.outcomes() == [("dismissed", "github")]

    await case.github("reopened")
    assert await case.state() == ("submitted", "open")


@pytest.mark.asyncio
@pytest.mark.parametrize("closer", [OWNER, WRITER], ids=["reviewer", "contributor"])
async def test_reopened_suggestion_can_be_approved(case: Case, closer: CurrentUser) -> None:
    await case.suggest()
    await case.close(closer)

    await case.reopen()
    assert await case.queue() == [case.session_id]
    await case.suggestions.approve(case.project_id, case.session_id, OWNER)

    assert await case.state() == ("merged", "merged")
    assert (await case.outcomes())[-1] == ("accepted", "owner")


@pytest.mark.asyncio
async def test_unanswered_feedback_returns_to_the_contributor(case: Case) -> None:
    await case.suggest()
    await case.suggestions.request_changes(
        case.project_id,
        case.session_id,
        SuggestionRequestChangesRequest(feedback="Please fix"),
        OWNER,
    )
    await case.close()

    await case.reopen(WRITER)

    # Reopening must not skip the checks that a resubmission runs.
    assert await case.state() == ("changes-requested", "open")
    assert await case.queue() == []
    await case.suggestions.reopen(case.project_id, case.session_id, WRITER)
    assert await case.state() == ("active", "open")


@pytest.mark.asyncio
async def test_merging_a_reopened_rejection_accepts_the_suggestion(case: Case) -> None:
    await case.suggest()
    await case.suggestions.reject(
        case.project_id, case.session_id, SuggestionRejectRequest(reason="No"), OWNER
    )
    await case.reopen()

    await case.merge()

    assert await case.state() == ("merged", "merged")
    assert await case.outcomes() == [("rejected", "owner"), ("accepted", "owner")]


@pytest.mark.asyncio
async def test_githubs_report_of_our_own_rejection_changes_nothing(case: Case) -> None:
    await case.suggest()
    await case.suggestions.reject(
        case.project_id, case.session_id, SuggestionRejectRequest(reason="No"), OWNER
    )

    await case.github("closed")

    assert await case.state() == ("rejected", "closed")
    assert await case.outcomes() == [("rejected", "owner")]


EARLIER, LATER = timedelta(minutes=-5), timedelta(minutes=5)


@pytest.mark.asyncio
async def test_late_reopen_does_not_undo_a_newer_rejection(case: Case) -> None:
    await case.suggest()
    await case.suggestions.reject(
        case.project_id, case.session_id, SuggestionRejectRequest(reason="No"), OWNER
    )
    await case.pushed()

    await case.github("reopened", EARLIER)

    assert await case.state() == ("rejected", "closed")
    linked = await case.db.scalar(
        select(SuggestionOutcome.outcome).where(
            SuggestionOutcome.project_id == case.project_id,
            SuggestionOutcome.session_id.is_not(None),
        )
    )
    assert linked == "rejected"


@pytest.mark.asyncio
async def test_late_close_does_not_dismiss_a_reopened_suggestion(case: Case) -> None:
    await case.suggest()
    await case.close(WRITER)
    await case.reopen()
    await case.pushed()

    await case.github("closed", EARLIER)

    assert await case.state() == ("submitted", "open")
    assert await case.outcomes() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "sent"),
    [("synced", LATER), ("synced", timedelta(0)), ("failed", EARLIER)],
    ids=["newer", "same-second", "push-failed"],
)
async def test_event_that_no_push_replaced_still_counts(
    case: Case, status: str, sent: timedelta
) -> None:
    await case.suggest()
    await case.pushed(status)

    await case.github("closed", sent)

    assert await case.state() == ("discarded", "closed")
