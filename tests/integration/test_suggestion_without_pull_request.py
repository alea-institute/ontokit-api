"""PostgreSQL and git proofs that an unfinished auto-submission never loses its edit."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import PullRequest
from ontokit.models.suggestion_outcome import SuggestionOutcome
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.services import pull_request_service
from ontokit.services.suggestion_service import SuggestionService

REVIEWER = CurrentUser(id="reviewer", name="Reviewer", email="r@example.test", roles=[])
SESSION = "stranded"
BRANCH = "suggest/stranded"
BASE = (
    b"@prefix owl: <http://www.w3.org/2002/07/owl#> .\n<http://example.test/o> a owl:Ontology .\n"
)
EDIT = BASE + b"<http://example.test/o#New> a owl:Class .\n"


class Case:
    def __init__(self, db: AsyncSession, git: BareGitRepositoryService, project_id: UUID) -> None:
        self.db = db
        self.git = git
        self.project_id = project_id

    async def add(self, status: str) -> None:
        self.db.add(
            SuggestionSession(
                project_id=self.project_id,
                session_id=SESSION,
                branch=BRANCH,
                user_id="author",
                beacon_token="synthetic-test-token",
                changes_count=1,
                status=status,
                last_activity=datetime.now(UTC) - timedelta(hours=1),
            )
        )
        await self.db.commit()
        self.db.expunge_all()

    async def state(self) -> tuple[str, int | None]:
        await self.db.rollback()
        row = await self.db.execute(
            select(SuggestionSession.status, SuggestionSession.pr_number).where(
                SuggestionSession.project_id == self.project_id
            )
        )
        return row.tuples().one()

    async def count(self, model: type[PullRequest] | type[SuggestionOutcome]) -> int:
        return (
            await self.db.scalar(
                select(func.count()).select_from(model).where(model.project_id == self.project_id)
            )
            or 0
        )

    def main(self) -> bytes:
        return self.git.get_file_from_branch(self.project_id, "main", "ontology.ttl")


@pytest_asyncio.fixture
async def case(real_db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[Case]:
    project_id = uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, BASE, "ontology.ttl")
    git.create_branch(project_id, BRANCH, "main")
    git.commit_changes(
        project_id=project_id,
        ontology_content=EDIT,
        filename="ontology.ttl",
        message="Suggest a class",
        author_name="Author",
        author_email="a@example.test",
        branch_name=BRANCH,
    )
    project = Project(
        id=project_id,
        name="Stranded",
        owner_id="owner",
        source_file_path=f"projects/{project_id}/ontology.ttl",
    )
    project.members = [
        ProjectMember(user_id="reviewer", role="owner"),
        ProjectMember(user_id="author", role="editor"),
    ]
    real_db_session.add(project)
    await real_db_session.commit()
    try:
        with (
            patch.object(pull_request_service, "get_git_service", return_value=git),
            # The shared job pool would outlive this test's event loop.
            patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)),
        ):
            yield Case(real_db_session, git, project_id)
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == project_id))
        await real_db_session.commit()


@pytest.mark.asyncio
async def test_approval_without_a_pull_request_does_not_claim_a_merge(case: Case) -> None:
    await case.add("auto-submitted")

    with pytest.raises(HTTPException) as refused:
        await SuggestionService(case.db, case.git).approve(case.project_id, SESSION, REVIEWER)

    assert refused.value.status_code == 409
    assert await case.state() == ("auto-submitted", None)
    assert await case.count(SuggestionOutcome) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["active", "auto-submitted"])
async def test_sweep_finishes_a_submission_and_its_approval_lands(case: Case, status: str) -> None:
    await case.add(status)
    service = SuggestionService(case.db, case.git)

    assert await service.auto_submit_stale_sessions() == 1
    assert await case.state() == ("auto-submitted", 1)
    await service.approve(case.project_id, SESSION, REVIEWER)

    assert (await case.state())[0] == "merged"
    assert case.main() == EDIT


@pytest.mark.asyncio
async def test_two_workers_finish_a_stranded_submission_once(case: Case) -> None:
    await case.add("auto-submitted")
    sessions = async_sessionmaker(case.db.bind, expire_on_commit=False)
    async with sessions() as first, sessions() as second:
        counts = await asyncio.wait_for(
            asyncio.gather(
                SuggestionService(first, case.git).auto_submit_stale_sessions(),
                SuggestionService(second, case.git).auto_submit_stale_sessions(),
            ),
            timeout=20,
        )

    assert sorted(counts) == [0, 1]
    assert await case.count(PullRequest) == 1


@pytest.mark.asyncio
async def test_failed_submission_is_retried_by_the_next_sweep(case: Case) -> None:
    await case.add("active")
    service = SuggestionService(case.db, case.git)
    create = service._create_pr_for_session
    with patch.object(service, "_create_pr_for_session", side_effect=RuntimeError("lost")):
        assert await service.auto_submit_stale_sessions() == 0
    assert await case.state() == ("active", None)

    service._create_pr_for_session = create  # type: ignore[method-assign]
    assert await service.auto_submit_stale_sessions() == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("sweep", ["auto_submit_stale_sessions", "auto_accept_ripe_sessions"])
async def test_lost_claim_does_not_keep_the_row_locked(case: Case, sweep: str) -> None:
    """The losing worker goes on to other suggestions; the winner must not wait for them."""
    await case.add("active" if sweep == "auto_submit_stale_sessions" else "submitted")
    await case.db.execute(
        update(SuggestionSession)
        .where(SuggestionSession.project_id == case.project_id)
        .values(auto_accept_after=datetime.now(UTC) - timedelta(minutes=1))
    )
    await case.db.commit()
    sessions = async_sessionmaker(case.db.bind, expire_on_commit=False)
    row = select(SuggestionSession.id).where(SuggestionSession.project_id == case.project_id)
    async with sessions() as winner, sessions() as loser:
        await winner.execute(
            update(SuggestionSession)
            .where(SuggestionSession.project_id == case.project_id)
            .values(
                status="auto-submitted",
                last_activity=datetime.now(UTC),
                auto_accept_claimed_until=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        losing = asyncio.create_task(getattr(SuggestionService(loser, case.git), sweep)())
        await asyncio.sleep(0.5)
        await winner.commit()

        assert await asyncio.wait_for(losing, timeout=10) == 0
        await winner.execute(row.with_for_update(nowait=True))
