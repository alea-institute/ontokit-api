"""PostgreSQL proofs that each local pull request owns its own GitHub mirror."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.project import Project
from ontokit.models.pull_request import GitHubIntegration, PRStatus, PullRequest
from ontokit.services.github_service import GitHubService
from ontokit.services.pull_request_service import PullRequestService


class FakeGitHub(GitHubService):
    """GitHub's documented responses, including the list endpoint's missing ``merged``."""

    def __init__(self) -> None:
        self.pulls: list[dict[str, Any]] = []

    def add(self, state: str, *, merged: bool = False) -> int:
        number = len(self.pulls) + 1
        stamp = f"2026-12-01T00:00:{number:02d}Z"
        self.pulls.append(
            {
                "number": number,
                "title": "Topic",
                "body": None,
                "state": state,
                "html_url": f"https://github.example/org/repo/pull/{number}",
                "head": {"ref": "topic"},
                "base": {"ref": "main"},
                "user": {"login": "octocat"},
                "created_at": stamp,
                "updated_at": stamp,
                "merged_at": stamp if merged else None,
                "merged": merged,
            }
        )
        return number

    async def _request(
        self, method: str, endpoint: str, token: str, data: dict[str, Any] | None = None
    ) -> dict[str, Any] | list[dict[str, Any]]:
        del token
        path = endpoint.split("?")[0]
        if path.endswith("/pulls"):
            if method == "POST":
                return self.pulls[self.add("open") - 1]
            return [{k: v for k, v in pull.items() if k != "merged"} for pull in self.pulls]
        parts = path.split("/")
        pull = self.pulls[int(parts[5]) - 1]
        if parts[-1] == "merge":
            pull.update(state="closed", merged=True, merged_at="2026-12-02T00:00:00Z")
            return {"merged": True}
        if method == "PATCH" and data and data.get("state") not in (None, pull["state"]):
            if pull["merged"]:
                raise RuntimeError("422: a merged pull request cannot change state")
            pull["state"] = data["state"]
        return pull


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    real_db_session.add(Project(id=result, name="Mirror identity", owner_id="owner"))
    await real_db_session.flush()
    real_db_session.add(
        GitHubIntegration(project_id=result, repo_owner="org", repo_name="repo", sync_enabled=True)
    )
    await real_db_session.commit()
    try:
        yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == result))
        await real_db_session.commit()


async def _sync(
    db: AsyncSession, project_id: UUID, github: FakeGitHub, status: PRStatus, *, number: int = 1
) -> PullRequest:
    integration = await db.scalar(
        select(GitHubIntegration).where(GitHubIntegration.project_id == project_id)
    )
    row = PullRequest(
        project_id=project_id,
        pr_number=number,
        title="Topic",
        source_branch="topic",
        target_branch="main",
        author_id="owner",
        status=status.value,
    )
    db.add(row)
    await db.commit()
    service = PullRequestService(db, git_service=MagicMock(), github_service=github)
    service._get_github_token = AsyncMock(  # type: ignore[method-assign]
        return_value=(integration, "token")
    )
    await service._sync_pull_request_to_github(project_id, row)
    return row


@pytest.mark.asyncio
async def test_reused_branch_does_not_adopt_a_merged_pull_request(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    github = FakeGitHub()
    github.add("closed", merged=True)

    row = await _sync(real_db_session, project_id, github, PRStatus.OPEN)

    assert (row.github_sync_status, row.github_pr_number) == ("synced", 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [PRStatus.CLOSED, PRStatus.MERGED])
@pytest.mark.parametrize("second", [PRStatus.OPEN, PRStatus.MERGED])
async def test_reused_branch_does_not_take_another_records_mirror(
    real_db_session: AsyncSession, project_id: UUID, first: PRStatus, second: PRStatus
) -> None:
    github = FakeGitHub()

    earlier = await _sync(real_db_session, project_id, github, first)
    later = await _sync(real_db_session, project_id, github, second, number=2)

    assert (earlier.github_sync_status, earlier.github_pr_number) == ("synced", 1)
    assert (later.github_sync_status, later.github_pr_number) == ("synced", 2)
    assert github.pulls[0]["state"] == "closed"
    assert github.pulls[1]["merged"] is (second is PRStatus.MERGED)


@pytest.mark.asyncio
async def test_unclaimed_closed_pull_request_is_still_reopened(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    github = FakeGitHub()
    github.add("closed")

    row = await _sync(real_db_session, project_id, github, PRStatus.OPEN)

    assert (row.github_sync_status, row.github_pr_number) == ("synced", 1)
    assert github.pulls[0]["state"] == "open"


@pytest.mark.asyncio
async def test_numbers_from_another_repository_are_not_claims(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    """Reconnecting to a new repository restarts GitHub's numbering."""
    earlier = await _sync(real_db_session, project_id, FakeGitHub(), PRStatus.CLOSED)
    earlier.github_repo_name = "previous-repo"
    await real_db_session.commit()
    github = FakeGitHub()
    github.add("closed")

    later = await _sync(real_db_session, project_id, github, PRStatus.OPEN, number=2)

    assert (later.github_sync_status, later.github_pr_number) == ("synced", 1)
