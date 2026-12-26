"""A diverged mirror tells the project's admin what is true and what settles it.

PostgreSQL, git, the webhook handler, and the sync are real. A bare repository on disk
stands in for GitHub, so nothing reaches the network.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock

import pygit2
import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.project import Project
from ontokit.models.pull_request import GitHubIntegration, PullRequest
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.schemas.pull_request import GitHubIntegrationResponse
from ontokit.services import mirror_credential
from ontokit.services.pull_request_service import PullRequestService
from tests.integration.test_github_merge_pending import EDIT, OWNER, Case

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def case(
    real_db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Case]:
    monkeypatch.setattr(
        mirror_credential, "resolve_mirror_credential", AsyncMock(return_value="local-token")
    )
    monkeypatch.setattr(PullRequestService, "_get_github_token", AsyncMock(return_value=None))
    result = Case(real_db_session, tmp_path)
    await result.create(approvals=0)
    yield result
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id == result.project_id))
    await real_db_session.commit()


async def mirror(case: Case) -> GitHubIntegrationResponse:
    await case.db.rollback()
    case.db.expire_all()
    response = await case.service.get_github_integration(case.project_id, OWNER)
    assert response is not None
    return response


def commit_on_github(case: Case, content: bytes) -> None:
    head = case.github.references["refs/heads/main"].peel(pygit2.Commit)
    tree = case.github.TreeBuilder(head.tree)
    tree.insert("ontology.ttl", case.github.create_blob(content), pygit2.enums.FileMode.BLOB)
    author = pygit2.Signature("Octo Cat", "octo@example.test")
    case.github.create_commit(
        "refs/heads/main", author, author, "Edit on GitHub", tree.write(), [head.id]
    )


def heads(case: Case) -> tuple[str, str]:
    ours = case.git.get_repository(case.project_id).get_branch_commit_hash("main")
    return ours, str(case.github.references["refs/heads/main"].target)


@pytest.mark.asyncio
@pytest.mark.parametrize("squash", [False, True], ids=["merge-commit", "squash"])
async def test_admin_is_led_from_a_github_merge_back_to_a_working_mirror(
    case: Case, squash: bool
) -> None:
    await case.webhook(case.merge_on_github(squash=squash))
    await case.sync()
    before = heads(case)

    waiting = await mirror(case)

    assert waiting.sync_status == "diverged"
    assert waiting.divergence is not None
    assert (waiting.divergence.state, waiting.divergence.pull_requests) == ("edits_waiting", [1])
    assert waiting.sync_error is not None and "#1" in waiting.sync_error
    assert heads(case) == before  # Looking changes neither side.

    await case.merge_here()

    # No sync has run since, and yet the answer has moved on.
    settled = await mirror(case)
    assert settled.divergence is not None
    assert (settled.divergence.state, settled.divergence.pull_requests) == ("same_content", [])
    target = settled.divergence.reset_to
    assert target is not None
    assert settled.sync_error is not None and target[:12] in settled.sync_error

    # The admin follows the advice; the commit it names exists on GitHub.
    case.github.references["refs/heads/main"].set_target(pygit2.Oid(hex=target))
    await case.sync()

    done = await mirror(case)
    assert (done.sync_status, done.sync_error, done.divergence) == ("idle", None, None)
    ours, theirs = heads(case)
    assert ours == theirs
    assert case.ontology() == EDIT


@pytest.mark.asyncio
async def test_direct_commit_on_github_is_called_a_loss_before_a_reset(case: Case) -> None:
    commit_on_github(case, EDIT)
    await case.sync()

    found = await mirror(case)

    assert found.divergence is not None
    assert found.divergence.state == "commits_only_on_github"
    assert found.divergence.commits_only_on_github == 1
    assert found.sync_error is not None and "a reset removes them" in found.sync_error


@pytest.mark.asyncio
async def test_conflicting_change_on_github_is_not_called_the_same(case: Case) -> None:
    commit_on_github(case, b"# theirs\n")
    case.git.commit_changes(case.project_id, b"# ours\n", "ontology.ttl", "Ours")
    await case.sync()

    found = await mirror(case)

    assert found.divergence is not None
    assert found.divergence.state == "commits_only_on_github"


@pytest.mark.asyncio
async def test_suggestion_awaiting_approval_is_named(case: Case) -> None:
    pr_id = await case.db.scalar(
        select(PullRequest.id).where(PullRequest.project_id == case.project_id)
    )
    case.db.add(
        SuggestionSession(
            project_id=case.project_id,
            user_id="writer",
            session_id=f"s-{case.project_id.hex}",
            branch="edit",
            beacon_token="synthetic-test-token",
            changes_count=1,
            status="submitted",
            pr_id=pr_id,
            pr_number=1,
        )
    )
    await case.db.commit()
    await case.webhook(case.merge_on_github())
    await case.sync()

    found = await mirror(case)

    assert found.divergence is not None
    assert (found.divergence.state, found.divergence.pull_requests) == ("edits_waiting", [1])


@pytest.mark.asyncio
async def test_pull_request_refused_here_is_not_offered_again(case: Case) -> None:
    await case.webhook(case.merge_on_github())
    await case.db.execute(
        update(PullRequest).where(PullRequest.project_id == case.project_id).values(status="closed")
    )
    await case.db.commit()
    await case.sync()

    found = await mirror(case)

    assert found.divergence is not None
    assert (found.divergence.state, found.divergence.pull_requests) == (
        "commits_only_on_github",
        [],
    )


@pytest.mark.asyncio
async def test_unreadable_repository_keeps_the_stored_text(case: Case) -> None:
    await case.webhook(case.merge_on_github())
    await case.sync()
    case.git.delete_repository(case.project_id)

    found = await mirror(case)

    assert (found.sync_status, found.divergence) == ("diverged", None)
    assert found.sync_error is not None and "outbound-only" in found.sync_error
    stored = await case.db.scalar(
        select(GitHubIntegration.sync_error).where(GitHubIntegration.project_id == case.project_id)
    )
    assert found.sync_error == stored
