"""PostgreSQL proof that the longest accepted PR title can notify people."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.models.notification import Notification
from ontokit.models.project import Project, ProjectMember
from ontokit.models.pull_request import PRStatus, PullRequest
from ontokit.schemas.pull_request import PRCreate, PRMergeRequest, ReviewCreate
from ontokit.services.pull_request_service import PullRequestService

LONGEST_TITLE = "T" * 499 + "!"


@pytest.mark.asyncio
async def test_longest_pr_title_survives_open_review_and_merge(
    real_db_session: AsyncSession,
) -> None:
    """Every step commits before it notifies, so a failed notification is a false 500."""
    db = real_db_session
    project_id = uuid4()
    project = Project(id=project_id, name="Long titles", owner_id="owner")
    project.members = [
        ProjectMember(user_id="owner", role="owner"),
        ProjectMember(user_id="editor", role="editor"),
    ]
    db.add(project)
    await db.commit()

    git = MagicMock()
    git.repository_exists.return_value = True
    git.get_default_branch.return_value = "main"
    branches = [MagicMock(commit_hash="b" * 40), MagicMock(commit_hash="c" * 40)]
    branches[0].name, branches[1].name = "main", "work"
    git.list_branches.return_value = branches
    git.get_commits_between.return_value = [MagicMock()]
    git.merge_branch.return_value = MagicMock(success=True, merge_commit_hash="a" * 40)
    git.get_branch_commit_hash.return_value = "b" * 40
    service = PullRequestService(db, git_service=git)
    owner = CurrentUser(id="owner", email=None, name="Owner")
    editor = CurrentUser(id="editor", email=None, name="Editor")

    try:
        with (
            patch.object(service, "_sync_pull_request_to_github", AsyncMock()),
            patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)),
        ):
            created = await service.create_pull_request(
                project_id,
                PRCreate(title=LONGEST_TITLE, source_branch="work", target_branch="main"),
                editor,
            )
            await service.create_review(
                project_id, created.pr_number, ReviewCreate(status="approved"), owner
            )
            merged = await service.merge_pull_request(
                project_id, created.pr_number, PRMergeRequest(), owner
            )
        assert merged.success

        stored = await db.scalar(select(PullRequest).where(PullRequest.project_id == project_id))
        assert stored is not None
        assert (stored.title, stored.status) == (LONGEST_TITLE, PRStatus.MERGED.value)
        rows = await db.execute(
            select(Notification.type, Notification.title).where(
                Notification.project_id == project_id
            )
        )
        titles = dict(rows.tuples().all())
        assert titles.keys() == {"pr_opened", "pr_review", "pr_merged"}
        for title in titles.values():
            assert len(title) == 500
            assert title.endswith("…")
        assert titles["pr_opened"].startswith("PR #1: TTT")
    finally:
        await db.rollback()
        await db.execute(delete(Project).where(Project.id == project_id))
        await db.commit()
