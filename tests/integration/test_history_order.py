"""An entity's history follows its branch, whichever commit is recorded first.

A source save records its own changes at once. Imports, merges, and syncs are recorded by a
job, which may run after a later save. PostgreSQL, git, and the reconciler are real.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pygit2
import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.change_event import EntityChangeEvent
from ontokit.models.project import Project
from ontokit.services.change_event_service import ChangeEventService
from ontokit.services.change_history_reconciler import (
    ChangeHistoryReconciler,
    advance_inline_watermark,
    read_history_graph,
)

pytestmark = pytest.mark.integration

IRI = "http://example.test/o#A"
START = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)


class Branch:
    def __init__(self, db: AsyncSession, git: BareGitRepositoryService, project_id: UUID) -> None:
        self.db, self.git, self.project_id = db, git, project_id
        self.repo = git.get_repository(project_id).repo
        self.sessions = async_sessionmaker(db.bind, expire_on_commit=False)

    def commit(self, label: str, seconds: int) -> pygit2.Commit:
        content = (
            f"<{IRI}> a <http://www.w3.org/2002/07/owl#Class> ; "
            f'<http://www.w3.org/2000/01/rdf-schema#label> "{label}" .\n'
        ).encode()
        tree = self.repo.TreeBuilder()
        tree.insert("ontology.ttl", self.repo.create_blob(content), pygit2.enums.FileMode.BLOB)
        when = int((START + timedelta(seconds=seconds)).timestamp())
        who = pygit2.Signature("Editor", "editor@example.test", when)
        ref = self.repo.references.get("refs/heads/main")
        oid = self.repo.create_commit(
            None, who, who, label, tree.write(), [ref.target] if ref is not None else []
        )
        self.repo.references.create("refs/heads/main", oid, force=True)
        return self.repo[oid].peel(pygit2.Commit)

    async def save(self, label: str, seconds: int) -> None:
        """Commit and record at once, as a source save does."""
        commit = self.commit(label, seconds)
        parent = commit.parents[0]
        before, after = (read_history_graph(item, "ontology.ttl") for item in (parent, commit))
        assert after is not None
        await ChangeEventService(self.db).record_events_from_diff(
            self.project_id,
            "main",
            before,
            after,
            "editor",
            "Editor",
            str(commit.id),
            occurred_at=datetime.fromtimestamp(commit.commit_time, UTC),
            auto_commit=False,
        )
        await advance_inline_watermark(
            self.db, self.project_id, "main", str(parent.id), str(commit.id)
        )
        await self.db.commit()

    async def reconcile(self) -> None:
        async with self.sessions() as session:
            await ChangeHistoryReconciler(session, self.git).reconcile_branch(
                self.project_id, "main"
            )

    async def labels(self) -> list[str]:
        """Read the entity's history as the page shows it, newest first."""
        history = await ChangeEventService(self.db).get_entity_history(
            self.project_id, IRI, branch="main"
        )
        return [event.new_values["labels"][0] for event in history.events if event.new_values]


@pytest_asyncio.fixture
async def branch(real_db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[Branch]:
    db, project_id = real_db_session, uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    pygit2.init_repository(str(tmp_path / f"{project_id}.git"), bare=True, initial_head="main")
    db.add(
        Project(
            id=project_id, name="Order", owner_id="owner", source_file_path="projects/ontology.ttl"
        )
    )
    await db.commit()
    yield Branch(db, git, project_id)
    await db.rollback()
    await db.execute(delete(Project).where(Project.id == project_id))
    await db.commit()


@pytest.mark.asyncio
async def test_save_before_the_import_is_recorded_stays_newest(branch: Branch) -> None:
    branch.commit("Imported", seconds=0)
    await branch.save("Edited", seconds=5)

    await branch.reconcile()

    assert await branch.labels() == ["Edited", "Imported"]


@pytest.mark.asyncio
async def test_landing_between_two_saves_takes_its_place(branch: Branch) -> None:
    branch.commit("Imported", seconds=0)
    await branch.reconcile()
    await branch.save("First", seconds=5)
    branch.commit("Merged", seconds=10)
    await branch.save("Second", seconds=15)

    await branch.reconcile()
    await branch.save("Third", seconds=20)

    assert await branch.labels() == ["Third", "Second", "Merged", "First", "Imported"]


@pytest.mark.asyncio
async def test_commits_of_the_same_second_keep_their_order(branch: Branch) -> None:
    """Neighbouring events are then a microsecond apart, with no room for another."""
    branch.commit("Imported", seconds=0)
    await branch.reconcile()
    await branch.save("First", seconds=5)
    branch.commit("Merged", seconds=5)
    branch.commit("Merged again", seconds=5)
    await branch.save("Second", seconds=5)
    await branch.save("Third", seconds=5)

    await branch.reconcile()

    assert await branch.labels() == [
        "Third",
        "Second",
        "Merged again",
        "Merged",
        "First",
        "Imported",
    ]
    times = await branch.db.scalars(
        select(EntityChangeEvent.created_at).where(
            EntityChangeEvent.project_id == branch.project_id
        )
    )
    assert max(times) < START + timedelta(seconds=6)


@pytest.mark.asyncio
async def test_event_of_a_rewritten_commit_moves_no_other(branch: Branch) -> None:
    """The first pass over an older database can meet events of commits that are gone."""
    branch.commit("Imported", seconds=0)
    await branch.save("First", seconds=5)
    branch.commit("Merged", seconds=10)
    await branch.save("Second", seconds=15)
    branch.db.add(
        EntityChangeEvent(
            project_id=branch.project_id,
            branch="main",
            entity_iri="http://example.test/o#Gone",
            entity_type="class",
            event_type="update",
            user_id="editor",
            commit_hash="ab" * 20,
            created_at=START + timedelta(minutes=30),
        )
    )
    await branch.db.commit()

    await branch.reconcile()

    assert await branch.labels() == ["Second", "Merged", "First", "Imported"]
    times = await branch.db.scalars(
        select(EntityChangeEvent.created_at)
        .where(
            EntityChangeEvent.project_id == branch.project_id, EntityChangeEvent.entity_iri == IRI
        )
        .order_by(EntityChangeEvent.created_at)
    )
    assert list(times) == [START + timedelta(seconds=seconds) for seconds in (0, 5, 10, 15)]


@pytest.mark.asyncio
async def test_first_pass_does_not_ask_git_about_every_pair(
    branch: Branch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each question walks the history, and the pass holds the branch lock meanwhile."""
    branch.commit("Imported", seconds=0)
    for number in range(1, 20):
        if number % 2:
            await branch.save(f"Saved {number}", seconds=number)
        else:
            branch.commit(f"Merged {number}", seconds=number)
    questions = 0
    ask = pygit2.Repository.descendant_of

    def counted(repo: pygit2.Repository, commit: pygit2.Oid, ancestor: pygit2.Oid) -> bool:
        nonlocal questions
        questions += 1
        return ask(repo, commit, ancestor)

    monkeypatch.setattr(pygit2.Repository, "descendant_of", counted, raising=False)

    await branch.reconcile()

    assert len(await branch.labels()) == 20
    assert questions == 0
