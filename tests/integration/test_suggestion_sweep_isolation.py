"""PostgreSQL proofs that one failing suggestion cannot starve a background sweep."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.project import Project, ProjectMember
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.services.suggestion_service import SuggestionService

EDITORS = ["editor-0", "editor-1", "editor-2"]


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    project = Project(id=result, name="Sweep", owner_id="owner")
    project.members.extend(ProjectMember(user_id=user, role="editor") for user in EDITORS)
    real_db_session.add(project)
    await real_db_session.commit()
    try:
        yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == result))
        await real_db_session.commit()


async def _add_sessions(
    db: AsyncSession, project_id: UUID, *, ripe: bool = False, member: bool = True, **values: object
) -> list[str]:
    """Add one expired session per user, oldest first."""
    names = [f"s{index}-{project_id.hex[:8]}" for index in range(3)]
    start = datetime.now(UTC) - timedelta(days=30)
    for index, name in enumerate(names):
        expired = start + timedelta(hours=index)
        db.add(
            SuggestionSession(
                project_id=project_id,
                user_id=EDITORS[index] if member else f"former-{index}",
                session_id=name,
                branch=f"suggest/{name}",
                beacon_token="synthetic-test-token",
                changes_count=1,
                status="submitted" if ripe else "active",
                last_activity=expired,
                auto_accept_after=expired if ripe else None,
                **values,
            )
        )
    await db.commit()
    db.expire_all()
    return names


def _fail_once(service: SuggestionService, method: str, argument: int) -> list[str]:
    """Replace ``method`` with one that fails for the first session it sees."""
    seen: list[str] = []

    async def step(*args: object, **_kwargs: object) -> None:
        subject = args[argument]
        seen.append(subject if isinstance(subject, str) else subject.session_id)  # type: ignore[attr-defined]
        if len(seen) == 1:
            # A merge conflict rolls back before it raises.
            await service.db.rollback()
            raise RuntimeError("synthetic failure")

    setattr(service, method, step)
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sweep", "method", "argument", "values"),
    [
        ("auto_submit_stale_sessions", "_create_pr_for_session", 1, {}),
        ("auto_submit_stale_sessions", "_resubmit_already_locked", 1, {"pr_number": 7}),
        ("auto_submit_stale_sessions", "_discard_session", 0, {"member": False}),
        ("auto_accept_ripe_sessions", "_approve_unchecked", 0, {"ripe": True}),
    ],
    ids=["submit", "resubmit", "discard", "accept"],
)
async def test_sweep_reaches_sessions_after_a_failure(
    real_db_session: AsyncSession,
    project_id: UUID,
    sweep: str,
    method: str,
    argument: int,
    values: dict[str, Any],
) -> None:
    names = await _add_sessions(real_db_session, project_id, **values)
    git = MagicMock()
    git.get_default_branch.return_value = "main"
    service = SuggestionService(real_db_session, git)
    service._enqueue_branch_refresh = AsyncMock()  # type: ignore[method-assign]
    service.trust.is_auto_accept_eligible = MagicMock(return_value=True)  # type: ignore[method-assign]
    seen = _fail_once(service, method, argument)

    await getattr(service, sweep)()

    assert sorted(seen) == names


@pytest.mark.asyncio
async def test_failed_submission_returns_to_its_author(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    names = await _add_sessions(real_db_session, project_id)
    service = SuggestionService(real_db_session, MagicMock())
    seen = _fail_once(service, "_create_pr_for_session", 1)

    assert await service.auto_submit_stale_sessions() == 2

    await real_db_session.rollback()
    rows = await real_db_session.execute(
        select(SuggestionSession.session_id, SuggestionSession.status).where(
            SuggestionSession.project_id == project_id
        )
    )
    states = dict(rows.tuples().all())
    assert states == {name: "active" if name == seen[0] else "auto-submitted" for name in names}


@pytest.mark.asyncio
async def test_sweep_skips_a_session_deleted_while_it_ran(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    names = await _add_sessions(real_db_session, project_id)
    service = SuggestionService(real_db_session, MagicMock())
    seen: list[str] = []

    async def delete_the_others(
        _project: UUID, session: SuggestionSession, *_: object, **__: object
    ) -> None:
        seen.append(session.session_id)
        await real_db_session.execute(
            delete(SuggestionSession)
            .where(
                SuggestionSession.project_id == project_id,
                SuggestionSession.session_id != session.session_id,
            )
            .execution_options(synchronize_session=False)
        )
        await real_db_session.commit()

    service._create_pr_for_session = delete_the_others  # type: ignore[method-assign,assignment]

    assert await service.auto_submit_stale_sessions() == 1
    assert len(seen) == 1 and seen[0] in names
