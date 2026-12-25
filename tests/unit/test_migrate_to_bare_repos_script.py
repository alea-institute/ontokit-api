"""The bare-repository migration keeps everything before it deletes the original."""

from pathlib import Path
from uuid import uuid4

import pygit2
import pytest

from scripts import migrate_to_bare_repos as migration

AUTHOR = pygit2.Signature("Editor", "editor@example.org")


def _commit(repo: pygit2.Repository, ref: str, text: str, parents: list[pygit2.Oid]) -> pygit2.Oid:
    builder = repo.TreeBuilder()
    builder.insert("ontology.ttl", repo.create_blob(text.encode()), pygit2.enums.FileMode.BLOB)
    return repo.create_commit(ref, AUTHOR, AUTHOR, text, builder.write(), parents)


@pytest.fixture
def source(tmp_path: Path) -> pygit2.Repository:
    """A project repository on 'main' with an unmerged draft, a tag, and a GitHub remote."""
    repo = pygit2.init_repository(str(tmp_path / str(uuid4())), initial_head="main")
    first = _commit(repo, "refs/heads/main", "first", [])
    draft = _commit(repo, "refs/heads/draft/new-terms", "draft", [first])
    repo.create_reference("refs/tags/v1", first)
    repo.create_reference("refs/remotes/origin/main", first)
    repo.remotes.create("origin", "https://example.org/ontology.git")
    repo.checkout("refs/heads/main", strategy=pygit2.enums.CheckoutStrategy.FORCE)
    assert draft != first
    return repo


def _refs(repo: pygit2.Repository) -> dict[str, str]:
    return {name: str(repo.references[name].target) for name in repo.references}


def _workdir(repo: pygit2.Repository) -> Path:
    assert repo.workdir is not None
    return Path(repo.workdir)


def test_every_branch_and_tag_survives_the_removal_of_the_original(
    source: pygit2.Repository, tmp_path: Path
) -> None:
    expected = _refs(source)
    workdir = _workdir(source)

    assert migration.migrate_all_repos(tmp_path) == (1, 0, 0)

    assert not workdir.exists()
    bare = pygit2.Repository(str(tmp_path / f"{workdir.name}.git"))
    assert bare.is_bare
    assert _refs(bare) == expected
    assert bare.head.name == "refs/heads/main"
    assert bare.revparse_single("draft/new-terms:ontology.ttl").data == b"draft"  # type: ignore[attr-defined]
    assert [(r.name, r.url) for r in bare.remotes] == [
        ("origin", "https://example.org/ontology.git")
    ]


def test_original_with_uncommitted_changes_is_kept(
    source: pygit2.Repository, tmp_path: Path
) -> None:
    ontology = _workdir(source) / "ontology.ttl"
    ontology.write_text("not committed")

    assert migration.migrate_all_repos(tmp_path) == (1, 0, 0)

    assert ontology.read_text() == "not committed"
