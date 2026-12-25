"""The bare-repository migration deletes its source, so it must keep every branch and tag."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pygit2
import pytest

from scripts import migrate_to_bare_repos as script

AUTHOR = pygit2.Signature("Editor", "editor@example.org", 1, 0)


def _commit(repo: pygit2.Repository, ref: str, content: str) -> pygit2.Oid:
    (Path(repo.workdir) / "o.ttl").write_text(content)
    repo.index.add("o.ttl")
    repo.index.write()
    parents = [repo.references[ref].target] if ref in repo.references else []
    return repo.create_commit(ref, AUTHOR, AUTHOR, content, repo.index.write_tree(), parents)


@pytest.fixture
def source(tmp_path: Path) -> pygit2.Repository:
    """A project with a suggestion branch that is ahead of main, and a tag."""
    repo = pygit2.init_repository(str(tmp_path / str(uuid4())), initial_head="main")
    base = _commit(repo, "refs/heads/main", "base")
    repo.references.create("refs/tags/v1", base)
    repo.references.create("refs/heads/suggest/x", base)
    _commit(repo, "refs/heads/suggest/x", "suggestion")
    repo.reset(base, pygit2.enums.ResetMode.HARD)
    return repo


def test_every_branch_and_tag_survives(source: pygit2.Repository, tmp_path: Path) -> None:
    refs = {name: source.references[name].target for name in source.references}
    source_path = Path(source.workdir)

    assert script.migrate_all_repos(tmp_path) == (1, 0, 0)

    bare = pygit2.Repository(str(tmp_path / f"{source_path.name}.git"))
    assert bare.is_bare and bare.head.name == "refs/heads/main"
    assert {name: bare.references[name].target for name in bare.references} == refs
    assert "suggest/x" in bare.branches.local
    assert not source_path.exists()


def test_an_incomplete_copy_fails_and_keeps_the_source(
    source: pygit2.Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_path = Path(source.workdir)
    real_refs = script._refs
    monkeypatch.setattr(
        script, "_refs", lambda repo: {} if repo.is_bare else real_refs(repo), raising=True
    )

    assert script.migrate_all_repos(tmp_path) == (0, 0, 1)

    assert source_path.exists()
    assert not (tmp_path / f"{source_path.name}.git").exists()


def test_uncommitted_work_keeps_the_source(source: pygit2.Repository, tmp_path: Path) -> None:
    source_path = Path(source.workdir)
    (source_path / "o.ttl").write_text("not committed")

    assert script.migrate_all_repos(tmp_path) == (1, 0, 0)

    assert (source_path / "o.ttl").read_text() == "not committed"


def test_a_repository_without_commits_migrates(tmp_path: Path) -> None:
    name = str(uuid4())
    pygit2.init_repository(str(tmp_path / name), initial_head="main")

    assert script.migrate_all_repos(tmp_path) == (1, 0, 0)

    bare = pygit2.Repository(str(tmp_path / f"{name}.git"))
    assert bare.head_is_unborn and list(bare.references) == []
