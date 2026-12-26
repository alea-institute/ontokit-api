"""One pull request that GitHub refuses cannot spoil the rest of the PR Party sweep."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.pr_party import PRPartyPR
from ontokit.services import pr_party_intake
from ontokit.services.pr_party_github import SearchedPR

UPDATED = datetime(2026, 12, 1, tzinfo=UTC)
MOVED = datetime(2026, 12, 2, tzinfo=UTC)


@pytest_asyncio.fixture
async def repo(real_db_session: AsyncSession) -> AsyncGenerator[str, None]:
    db, name = real_db_session, f"example/{uuid4().hex}"
    for number in (1, 2, 3, 4):
        db.add(
            PRPartyPR(
                repo_full_name=name,
                pr_number=number,
                state="open",
                head_sha="a" * 40,
                updated_at_github=UPDATED,
                missing_since=UPDATED if number == 3 else None,
            )
        )
    await db.commit()
    yield name
    await db.rollback()
    await db.execute(delete(PRPartyPR).where(PRPartyPR.repo_full_name == name))
    await db.commit()


def _found(repo: str, number: int, updated_at: datetime) -> SearchedPR:
    return SearchedPR(
        repo_full_name=repo,
        number=number,
        title="Title",
        state="open",
        updated_at=updated_at,
        created_at=UPDATED,
        author_login="author",
        author_node_id="node",
        author_type="User",
        html_url="https://example.test",
        node_id="node",
        draft=False,
    )


@pytest.mark.asyncio
async def test_a_refused_pull_request_spares_the_rest(
    real_db_session: AsyncSession, repo: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Number 1 fails, 2 and 3 are unchanged, and 4 is no longer in the search."""
    client = AsyncMock()
    client.search_org_open_prs.return_value = [
        _found(repo, 1, MOVED),
        _found(repo, 2, UPDATED),
        _found(repo, 3, UPDATED),
    ]
    monkeypatch.setattr(
        pr_party_intake, "refresh_pull_request", AsyncMock(side_effect=OSError("GitHub said 502"))
    )
    monkeypatch.setattr(pr_party_intake, "_run_reconcile", AsyncMock(return_value=None))

    async with AsyncSession(real_db_session.bind, expire_on_commit=False) as session:
        result = await pr_party_intake.sweep_open_prs(session, client=client, org="example")

    assert (result.total, result.synced, result.errors) == (3, 2, 1)
    rows = await real_db_session.execute(
        select(PRPartyPR.pr_number, PRPartyPR.missing_since.is_not(None)).where(
            PRPartyPR.repo_full_name == repo
        )
    )
    assert dict(rows.tuples().all()) == {1: False, 2: False, 3: False, 4: True}
