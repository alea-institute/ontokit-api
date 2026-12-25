"""Real-git proofs that listing a branch's commits does not read the whole history."""

from __future__ import annotations

import time
from pathlib import Path

import pygit2
import pytest

from ontokit.git.bare_repository import BareOntologyRepository


@pytest.fixture
def repository(tmp_path: Path) -> BareOntologyRepository:
    repo = pygit2.init_repository(str(tmp_path / "r.git"), bare=True)
    tree = repo.TreeBuilder().write()
    parent: list[pygit2.Oid] = []
    for index in range(4000):
        author = pygit2.Signature("Editor", "editor@example.test", 1_700_000_000 + index, 0)
        parent = [repo.create_commit(None, author, author, f"main {index}", tree, parent)]
    repo.references.create("refs/heads/main", parent[0])
    repo.references.create("refs/heads/topic", parent[0])
    return BareOntologyRepository(tmp_path / "r.git")


def _commit(
    repository: BareOntologyRepository,
    branch: str,
    message: str,
    *merged: str,
    when: int = 1_600_000_000,
) -> None:
    repo = repository.repo
    refs = [repo.references[f"refs/heads/{name}"] for name in (branch, *merged)]
    parents = [ref.peel(pygit2.Commit) for ref in refs]
    # A clock behind the shared history must not hide the commit.
    author = pygit2.Signature("Editor", "editor@example.test", when, 0)
    commit = repo.create_commit(
        None, author, author, message, parents[0].tree_id, [parent.id for parent in parents]
    )
    refs[0].set_target(commit)


def test_only_the_branch_commits_are_listed(repository: BareOntologyRepository) -> None:
    _commit(repository, "topic", "first")
    _commit(repository, "main", "elsewhere")
    _commit(repository, "topic", "update from main", "main")
    _commit(repository, "topic", "last")

    listed = {commit.message for commit in repository.get_commits_between("main", "topic")}

    assert listed == {"first", "update from main", "last"}
    assert repository.get_commits_between("topic", "main") == []


def test_early_dates_on_the_target_do_not_list_shared_commits(
    repository: BareOntologyRepository,
) -> None:
    """Git stops its walk by date, and a slow clock can stop it too soon."""
    _commit(repository, "topic", "first", when=1_700_010_000)
    for index in range(30):
        _commit(repository, "main", f"slow clock {index}")

    listed = [commit.message for commit in repository.get_commits_between("main", "topic")]

    assert listed == ["first"]


def test_cost_does_not_follow_the_history(repository: BareOntologyRepository) -> None:
    """A page of 100 pull requests counts commits 100 times in one request."""
    _commit(repository, "topic", "first")

    started = time.perf_counter()
    for _ in range(100):
        assert len(repository.get_commits_between("main", "topic")) == 1

    # Reading all 4,000 commits each time took about ten seconds.
    assert time.perf_counter() - started < 3.0
