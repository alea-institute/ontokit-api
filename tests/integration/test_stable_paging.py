"""PostgreSQL proofs that paging shows every row once when creation times tie.

Rows written in one transaction share ``now()``. Merge history is recorded
that way, so ties are the ordinary case and not a rare coincidence.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import PRStatus, PullRequest
from ontokit.services.project_service import ProjectService
from ontokit.services.pull_request_service import PullRequestService

COUNT = 45
PAGE = 10


@pytest.fixture
def owner() -> CurrentUser:
    return CurrentUser(id=f"owner-{uuid4()}", name="Owner", email="o@example.test", roles=[])


@pytest_asyncio.fixture
async def project_ids(
    real_db_session: AsyncSession, owner: CurrentUser
) -> AsyncIterator[set[UUID]]:
    ids = [uuid4() for _ in range(COUNT)]
    for index, project_id in enumerate(ids):
        project = Project(id=project_id, name=f"Paging {index}", owner_id=owner.id)
        project.members = [ProjectMember(user_id=owner.id, role="owner")]
        real_db_session.add(project)
    await real_db_session.commit()
    try:
        yield set(ids)
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id.in_(ids)))
        await real_db_session.commit()


@pytest.mark.asyncio
async def test_project_pages_show_every_project_once(
    real_db_session: AsyncSession, project_ids: set[UUID], owner: CurrentUser
) -> None:
    service = ProjectService(real_db_session, MagicMock())
    seen: list[UUID] = []
    for skip in range(0, COUNT, PAGE):
        page = await service.list_accessible(owner, skip=skip, limit=PAGE, filter_type="mine")
        seen.extend(item.id for item in page.items)

    assert len(seen) == COUNT
    assert set(seen) == project_ids


@pytest.mark.asyncio
async def test_pull_request_pages_show_every_number_once(
    real_db_session: AsyncSession, project_ids: set[UUID], owner: CurrentUser
) -> None:
    project_id = min(project_ids)
    # Insert out of order, so that storage order cannot pass for a sort.
    numbers = sorted(range(1, COUNT + 1), key=lambda number: number * 17 % 47)
    for number in numbers:
        real_db_session.add(
            PullRequest(
                project_id=project_id,
                pr_number=number,
                title=f"Merge {number}",
                source_branch=f"topic-{number}",
                target_branch="main",
                author_id=owner.id,
                status=PRStatus.MERGED.value,
            )
        )
        await real_db_session.flush()
    await real_db_session.commit()
    git = MagicMock()
    git.repository_exists.return_value = False
    service = PullRequestService(real_db_session, git)
    seen: list[int] = []
    for skip in range(0, COUNT, PAGE):
        page = await service.list_pull_requests(project_id, owner, skip=skip, limit=PAGE)
        seen.extend(item.pr_number for item in page.items)

    assert seen == list(range(COUNT, 0, -1))
