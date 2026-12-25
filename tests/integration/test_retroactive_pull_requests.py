"""Real-git proofs of which direct merges become pull request records."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.services.pull_request_service import PullRequestService

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")


class Repository:
    def __init__(self, db: AsyncSession, git: BareGitRepositoryService, project_id: UUID) -> None:
        self.db = db
        self.git = git
        self.project_id = project_id
        self._edits = 0

    def edit(self, branch: str) -> None:
        """Add a file of its own, so merges never conflict."""
        self._edits += 1
        self.git.commit_changes(
            self.project_id, b"# edit\n", f"{self._edits}.ttl", "Edit", branch_name=branch
        )

    def branch(self, name: str) -> None:
        self.git.create_branch(self.project_id, name, self.git.get_default_branch(self.project_id))
        self.edit(name)

    def merge(self, source: str, target: str, message: str | None = None) -> None:
        assert self.git.merge_branch(
            self.project_id,
            source,
            target,
            message or f"Merge branch '{source}' into {target}",
            "Dev",
            "dev@example.test",
        ).success

    async def listed(self) -> list[tuple[str, str]]:
        result = await PullRequestService(self.db, git_service=self.git).list_pull_requests(
            self.project_id, OWNER
        )
        return sorted((item.source_branch, item.target_branch) for item in result.items)


@pytest_asyncio.fixture
async def repository(real_db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[Repository]:
    project_id = uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, b"# start\n", "ontology.ttl")
    project = Project(id=project_id, name="Retroactive", owner_id=OWNER.id)
    project.members.append(ProjectMember(user_id=OWNER.id, role="owner"))
    real_db_session.add(project)
    await real_db_session.commit()
    try:
        yield Repository(real_db_session, git, project_id)
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == project_id))
        await real_db_session.commit()


@pytest.mark.asyncio
async def test_direct_merge_into_the_default_branch_is_recorded(repository: Repository) -> None:
    repository.branch("feature")
    repository.merge("feature", "main")

    assert await repository.listed() == [("feature", "main")]


@pytest.mark.asyncio
async def test_updating_a_feature_branch_is_not_a_pull_request(repository: Repository) -> None:
    repository.branch("feature")
    repository.branch("helper")
    repository.edit("main")
    repository.merge("main", "feature")
    repository.merge("helper", "feature")
    assert await repository.listed() == []

    # Landing the feature brings those merges into main's history.
    repository.merge("feature", "main")
    assert await repository.listed() == [("feature", "main")]


@pytest.mark.asyncio
async def test_pulling_the_default_branch_is_not_a_pull_request(repository: Repository) -> None:
    repository.branch("remote-main")
    repository.merge("remote-main", "main", "Merge branch 'main' of https://git.example.test/repo")

    assert await repository.listed() == []


@pytest.mark.asyncio
async def test_target_is_the_real_default_branch(repository: Repository) -> None:
    repo = repository.git.get_repository(repository.project_id)
    repo.create_branch("trunk", "main")
    repo.repo.set_head("refs/heads/trunk")
    repo.repo.references.delete("refs/heads/main")
    repository.branch("feature")
    repository.merge("feature", "trunk")

    assert await repository.listed() == [("feature", "trunk")]


@pytest.mark.asyncio
async def test_unstorable_branch_name_does_not_break_the_list(repository: Repository) -> None:
    repository.branch("feature")
    repository.merge("feature", "main", f"Merge branch '{'long/' * 80}name'")
    repository.branch("next")
    repository.merge("next", "main")

    assert await repository.listed() == [("next", "main")]
