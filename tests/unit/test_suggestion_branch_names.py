"""Suggestion branch names must not expose any part of a user ID."""

from __future__ import annotations

import pytest

from ontokit.services.suggestion_service import (
    parse_suggestion_branch,
    suggestion_branch_name,
)


def test_new_branch_name_has_no_user_material() -> None:
    assert suggestion_branch_name("s_0123456789abcdef") == "suggest/member/s_0123456789abcdef"


def test_parse_reads_new_and_legacy_shapes() -> None:
    assert parse_suggestion_branch("suggest/member/s_abc") == "s_abc"
    assert parse_suggestion_branch("suggest/anonymous/s_abc") == "s_abc"
    # Legacy: the middle segment is an 8-character user-ID prefix.
    assert parse_suggestion_branch("suggest/abcdef12/s_abc") == "s_abc"


@pytest.mark.parametrize(
    "branch", ["main", "suggest/", "suggest/x", "feature/a/b", "suggest/a/b/c"]
)
def test_parse_rejects_other_branches(branch: str) -> None:
    assert parse_suggestion_branch(branch) is None
