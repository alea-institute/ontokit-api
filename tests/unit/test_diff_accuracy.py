"""Real-git proofs that a diff names renames, counts lines, and reads any encoding."""

from __future__ import annotations

from pathlib import Path

import pygit2
import pytest

from ontokit.git.bare_repository import BareOntologyRepository

BODY = b"".join(b"<http://example.test/c%d> a <http://example.test/T> .\n" % n for n in range(40))


def _diff(tmp_path: Path, before: dict[str, bytes], after: dict[str, bytes]) -> list[object]:
    repo = pygit2.init_repository(str(tmp_path / "r.git"), bare=True)
    author = pygit2.Signature("Editor", "editor@example.test")
    commits: list[pygit2.Oid] = []
    for files in (before, after):
        builder = repo.TreeBuilder()
        for name, content in files.items():
            builder.insert(name, repo.create_blob(content), pygit2.enums.FileMode.BLOB)
        commits.append(
            repo.create_commit("refs/heads/main", author, author, "c", builder.write(), commits)
        )
    diff = BareOntologyRepository(tmp_path / "r.git").diff_versions(*map(str, commits))
    assert diff.total_additions == sum(change.additions for change in diff.changes)
    assert diff.total_deletions == sum(change.deletions for change in diff.changes)
    return [
        (change.change_type, change.old_path, change.path, change.additions, change.deletions)
        for change in diff.changes
    ]


@pytest.mark.parametrize(("extra", "added"), [(b"", 0), (b"# one more line\n", 1)])
def test_a_moved_file_is_one_rename(tmp_path: Path, extra: bytes, added: int) -> None:
    changes = _diff(tmp_path, {"old.ttl": BODY}, {"new.ttl": BODY + extra})

    assert changes == [("R", "old.ttl", "new.ttl", added, 0)]


def test_unrelated_files_are_not_a_rename(tmp_path: Path) -> None:
    changes = _diff(tmp_path, {"old.ttl": BODY}, {"new.txt": b"nothing alike\n"})

    assert sorted(changes) == [("A", None, "new.txt", 1, 0), ("D", None, "old.ttl", 0, 40)]


def test_lines_that_look_like_headers_are_counted(tmp_path: Path) -> None:
    changes = _diff(tmp_path, {"a.md": b"-- old\nkept\n"}, {"a.md": b"++ new\nkept\n"})

    assert changes == [("M", None, "a.md", 1, 1)]


def test_a_file_that_is_not_utf8_still_has_a_diff(tmp_path: Path) -> None:
    changes = _diff(tmp_path, {"a.owl": b"caf\xe9\n"}, {"a.owl": b"th\xe9\n"})

    assert changes == [("M", None, "a.owl", 1, 1)]
