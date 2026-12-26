"""PostgreSQL and git proofs that merging a suggestion's pull request resolves the suggestion."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.notification import Notification
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import PullRequest
from ontokit.models.suggestion_outcome import SuggestionOutcome
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.schemas.pull_request import PRMergeRequest
from ontokit.services.pull_request_service import PullRequestService
from ontokit.services.suggestion_service import SuggestionService

ONTOLOGY = b"<http://example.test/A> a <http://www.w3.org/2002/07/owl#Class> .\n"
OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")


class Case:
    def __init__(self, db: AsyncSession, git: BareGitRepositoryService) -> None:
        self.db, self.git = db, git
        self.project_id, self.branch = uuid4(), f"suggest/{uuid4().hex[:8]}"

    async def suggest(self, writer: str, status: str) -> None:
        self.git.initialize_repository(self.project_id, ONTOLOGY, "ontology.ttl")
        self.git.create_branch(self.project_id, self.branch, "main")
        self.git.commit_changes(
            self.project_id, ONTOLOGY * 2, "ontology.ttl", "Edit", branch_name=self.branch
        )
        self.db.add(Project(id=self.project_id, name="Page", owner_id="owner"))
        await self.db.flush()
        pr = PullRequest(
            id=uuid4(),
            project_id=self.project_id,
            pr_number=1,
            title="Suggestion",
            source_branch=self.branch,
            target_branch="main",
            author_id=writer,
            status="open",
        )
        self.db.add_all(
            [pr, ProjectMember(project_id=self.project_id, user_id="owner", role="owner")]
        )
        await self.db.flush()
        self.db.add(
            SuggestionSession(
                project_id=self.project_id,
                user_id=writer,
                session_id=f"s-{self.project_id.hex}",
                branch=self.branch,
                beacon_token="synthetic-test-token",
                changes_count=1,
                status=status,
                pr_id=pr.id,
                pr_number=1,
            )
        )
        await self.db.commit()

    async def merge(self) -> None:
        with patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)):
            await PullRequestService(self.db, self.git).merge_pull_request(
                self.project_id, 1, PRMergeRequest(), OWNER
            )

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

    async def told(self) -> list[str]:
        kinds = await self.db.scalars(
            select(Notification.type).where(Notification.project_id == self.project_id)
        )
        return sorted(kinds)

    async def message(self) -> tuple[str, str | None]:
        row = (
            await self.db.execute(
                select(Notification.title, Notification.body).where(
                    Notification.project_id == self.project_id
                )
            )
        ).one()
        return row[0], row[1]

    async def approve(self) -> None:
        with (
            patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)),
            patch(
                "ontokit.services.suggestion_service.get_pull_request_service",
                return_value=PullRequestService(self.db, self.git),
            ),
        ):
            await SuggestionService(self.db, self.git).approve(
                self.project_id, f"s-{self.project_id.hex}", OWNER
            )

    def main(self) -> str:
        return self.git.get_repository(self.project_id).get_branch_commit_hash("main")


async def _remove(db: AsyncSession, project_id: UUID) -> None:
    await db.rollback()
    await db.execute(delete(Notification).where(Notification.project_id == project_id))
    await db.execute(delete(Project).where(Project.id == project_id))
    await db.commit()


@pytest_asyncio.fixture
async def case(real_db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[Case]:
    result = Case(real_db_session, BareGitRepositoryService(str(tmp_path)))
    yield result
    await _remove(real_db_session, result.project_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["submitted", "auto-submitted", "changes-requested", "active"])
async def test_merge_resolves_the_suggestion_and_credits_its_author(
    case: Case, status: str
) -> None:
    await case.suggest("writer", status)

    await case.merge()

    assert await case.state() == ("merged", "merged")
    assert await case.outcomes() == [("accepted", "owner")]
    # One message, although the merge and the approval happen together.
    assert await case.told() == ["suggestion_approved"]
    assert await case.message() == (
        "Your suggestion was approved and merged",
        "PR #1: Suggestion",
    )


@pytest.mark.asyncio
async def test_owner_is_not_told_about_their_own_merge(case: Case) -> None:
    await case.suggest("owner", "submitted")

    await case.merge()

    assert await case.state() == ("merged", "merged")
    assert await case.told() == []


@pytest.mark.asyncio
async def test_decided_suggestion_keeps_its_decision(case: Case) -> None:
    await case.suggest("writer", "rejected")

    await case.merge()

    assert await case.state() == ("rejected", "merged")
    assert await case.outcomes() == []
    # Nobody approved the suggestion, so its author hears about the merge itself.
    assert await case.told() == ["pr_merged"]


@pytest.mark.asyncio
async def test_approval_sends_one_message(case: Case) -> None:
    await case.suggest("writer", "submitted")

    await case.approve()

    assert await case.state() == ("merged", "merged")
    assert await case.told() == ["suggestion_approved"]
    assert await case.message() == (
        "Your suggestion was approved and merged",
        "PR #1: Suggestion",
    )


@pytest.mark.asyncio
async def test_failure_to_resolve_leaves_nothing_merged(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    await case.suggest("writer", "submitted")
    before = case.main()
    monkeypatch.setattr(
        SuggestionService, "_record_terminal_outcome", AsyncMock(side_effect=RuntimeError("stop"))
    )

    with pytest.raises(RuntimeError, match="stop"):
        await case.merge()

    assert await case.state() == ("submitted", "open")
    assert case.main() == before


@pytest.mark.asyncio
async def test_approval_overtaken_by_the_page_merge_is_refused(
    case: Case, real_db_session: AsyncSession
) -> None:
    """The approval reads the suggestion, then the page merges it and records the outcome."""
    await case.suggest("writer", "submitted")
    reviewer = CurrentUser(id="reviewer", name="Reviewer", email="r@example.test")
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)

    async with sessions() as other:
        service = SuggestionService(other, case.git)
        project = await service._get_project(case.project_id)
        stale = await service._get_session(case.project_id, f"s-{case.project_id.hex}")
        await case.merge()
        assert stale.status == "submitted"
        with (
            patch.object(service, "_get_session", AsyncMock(return_value=stale)),
            pytest.raises(HTTPException) as refused,
        ):
            await service._approve_unchecked(stale.session_id, reviewer, project)

    assert refused.value.status_code == 400
    assert await case.state() == ("merged", "merged")
    assert [outcome for outcome, _ in await case.outcomes()] == ["accepted"]
