"""PostgreSQL and git proofs that a merge keeps both stores in agreement."""

from __future__ import annotations

import asyncio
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
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import PRStatus, PullRequest
from ontokit.schemas.pull_request import PRMergeRequest
from ontokit.services.branch_lock import branch_write_lock
from ontokit.services.pull_request_service import PullRequestService

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
BASE = b"@prefix ex: <https://example.test/> .\n"


class Scenario:
    """One project with a feature branch one commit ahead of main."""

    def __init__(self, project_id: UUID, git: BareGitRepositoryService, db: AsyncSession) -> None:
        self.project_id = project_id
        self.git = git
        self.db = db
        self.sessions = async_sessionmaker(db.bind, expire_on_commit=False)

    def head(self, branch: str) -> str | None:
        heads = {b.name: b.commit_hash for b in self.git.list_branches(self.project_id)}
        return heads.get(branch)

    def write(self, branch: str, content: bytes) -> None:
        self.git.commit_changes(
            self.project_id, content, "ontology.ttl", "Edit", branch_name=branch
        )

    async def pull_request(self) -> PullRequest:
        await self.db.rollback()
        row = await self.db.scalar(
            select(PullRequest)
            .where(PullRequest.project_id == self.project_id)
            .execution_options(populate_existing=True)
        )
        assert row is not None
        return row

    async def merge(self, db: AsyncSession, *, delete_source: bool = False) -> str | None:
        result = await PullRequestService(db, git_service=self.git).merge_pull_request(
            self.project_id, 1, PRMergeRequest(delete_source_branch=delete_source), OWNER
        )
        return result.merge_commit_hash


@pytest_asyncio.fixture
async def scenario(real_db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[Scenario]:
    project_id = uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, BASE, "ontology.ttl")
    git.create_branch(project_id, "feature", "main")
    project = Project(id=project_id, name="Merge consistency", owner_id=OWNER.id)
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
    result = Scenario(project_id, git, real_db_session)
    result.write("feature", BASE + b"ex:Added a ex:Thing .\n")
    try:
        with patch("ontokit.services.pull_request_service.enqueue_change_history", new=AsyncMock()):
            yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == project_id))
        await real_db_session.commit()


async def _settle_while_waiting(scenario: Scenario, status: PRStatus, action: str) -> int:
    """Commit ``status`` under the source lock while ``action`` waits; return its HTTP status."""
    async with scenario.sessions() as holder, scenario.sessions() as waiter:
        # A holder in another process owns only the database half of the lock.
        async with branch_write_lock(holder, scenario.project_id, "feature"):
            row = await holder.scalar(
                select(PullRequest).where(PullRequest.project_id == scenario.project_id)
            )
            assert row is not None
            service = PullRequestService(waiter, git_service=scenario.git)
            task = asyncio.create_task(
                scenario.merge(waiter)
                if action == "merge"
                else service.close_pull_request(scenario.project_id, 1, OWNER)
            )
            await asyncio.sleep(0.3)
            row.status = status.value
            await holder.commit()
        with pytest.raises(HTTPException) as refused:
            await asyncio.wait_for(task, timeout=5)
        return refused.value.status_code


@pytest.mark.asyncio
async def test_merge_refuses_a_pull_request_closed_while_it_waited(scenario: Scenario) -> None:
    before = scenario.head("main")

    assert await _settle_while_waiting(scenario, PRStatus.CLOSED, "merge") == 400

    assert scenario.head("main") == before
    assert (await scenario.pull_request()).status == PRStatus.CLOSED.value


@pytest.mark.asyncio
async def test_close_refuses_a_pull_request_merged_while_it_waited(scenario: Scenario) -> None:
    assert await _settle_while_waiting(scenario, PRStatus.MERGED, "close") == 400

    assert (await scenario.pull_request()).status == PRStatus.MERGED.value


@pytest.mark.asyncio
async def test_concurrent_merges_record_one_merge(scenario: Scenario) -> None:
    before = scenario.head("main")
    async with scenario.sessions() as first, scenario.sessions() as second:
        results = await asyncio.gather(
            scenario.merge(first), scenario.merge(second), return_exceptions=True
        )

    refusals = [result for result in results if isinstance(result, HTTPException)]
    assert [refusal.status_code for refusal in refusals] == [400]
    row = await scenario.pull_request()
    assert row.status == PRStatus.MERGED.value
    assert row.base_commit_hash == before
    assert row.merge_commit_hash == scenario.head("main") != before


@pytest.mark.asyncio
async def test_failed_commit_restores_both_branches(scenario: Scenario) -> None:
    before = scenario.head("main"), scenario.head("feature")
    async with scenario.sessions() as db:
        with (
            patch.object(db, "commit", AsyncMock(side_effect=ConnectionError("lost"))),
            pytest.raises(ConnectionError),
        ):
            await scenario.merge(db, delete_source=True)

    assert (scenario.head("main"), scenario.head("feature")) == before
    assert (await scenario.pull_request()).status == PRStatus.OPEN.value

    async with scenario.sessions() as db:
        merged = await scenario.merge(db, delete_source=True)
    row = await scenario.pull_request()
    assert row.base_commit_hash == before[0]
    assert row.merge_commit_hash == merged == scenario.head("main")
    assert scenario.head("feature") is None


@pytest.mark.asyncio
async def test_source_branch_survives_a_commit_made_after_the_merge(scenario: Scenario) -> None:
    async with scenario.sessions() as db:
        commit = db.commit
        late_head: list[str | None] = []

        async def commit_then_edit() -> None:
            await commit()
            if not late_head:
                scenario.write("feature", BASE + b"ex:Late a ex:Thing .\n")
                late_head.append(scenario.head("feature"))

        with patch.object(db, "commit", commit_then_edit):
            await scenario.merge(db, delete_source=True)

    assert (await scenario.pull_request()).status == PRStatus.MERGED.value
    assert scenario.head("feature") == late_head[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["feature", "main"])
async def test_missing_branch_is_a_conflict(scenario: Scenario, missing: str) -> None:
    scenario.git.get_repository(scenario.project_id).repo.references.delete(f"refs/heads/{missing}")
    async with scenario.sessions() as db:
        with pytest.raises(HTTPException) as refused:
            await scenario.merge(db)

    assert refused.value.status_code == 409
    assert (await scenario.pull_request()).status == PRStatus.OPEN.value
