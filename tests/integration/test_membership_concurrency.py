"""PostgreSQL proofs that simultaneous membership changes settle on one result."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.core.auth import CurrentUser
from ontokit.models.join_request import JoinRequest
from ontokit.models.project import Project, ProjectMember
from ontokit.schemas.join_request import JoinRequestAction
from ontokit.schemas.project import MemberCreate, MemberUpdate, TransferOwnership
from ontokit.services.join_request_service import JoinRequestService
from ontokit.services.project_service import ProjectService

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test", roles=[])
JOINER = CurrentUser(id="joiner", name="Joiner", email="joiner@example.test", roles=[])
ACTION = JoinRequestAction(response_message=None)


@pytest_asyncio.fixture
async def project_id(
    real_db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[UUID]:
    directory = MagicMock(
        get_user_info=AsyncMock(return_value=None), get_users_info=AsyncMock(return_value={})
    )
    monkeypatch.setattr("ontokit.services.user_service.get_user_service", lambda: directory)
    result = uuid4()
    project = Project(id=result, name="Membership", owner_id="owner", is_public=True)
    project.members = [
        ProjectMember(user_id="owner", role="owner"),
        ProjectMember(user_id="admin-a", role="admin"),
        ProjectMember(user_id="admin-b", role="admin"),
    ]
    real_db_session.add(project)
    await real_db_session.commit()
    try:
        yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == result))
        await real_db_session.commit()


async def _together(
    first: tuple[AsyncSession, Awaitable[object]], second: tuple[AsyncSession, Awaitable[object]]
) -> list[object]:
    """Run two calls so that neither commits before both have read the old state.

    A call that waits on the other's row lock cannot reach its commit, so the
    first commit goes ahead after a short wait.
    """
    ready = asyncio.Event()
    waiting = 0

    def hold(session: AsyncSession) -> None:
        commit = session.commit

        async def held_commit() -> None:
            nonlocal waiting
            waiting += 1
            if waiting == 2:
                ready.set()
            try:
                await asyncio.wait_for(ready.wait(), timeout=0.4)
            except TimeoutError:
                ready.set()
            await commit()

        session.commit = held_commit  # type: ignore[method-assign]

    hold(first[0])
    hold(second[0])
    return list(
        await asyncio.wait_for(
            asyncio.gather(first[1], second[1], return_exceptions=True), timeout=10
        )
    )


async def _roles(db: AsyncSession, project_id: UUID) -> dict[str, str]:
    await db.rollback()
    rows = await db.execute(
        select(ProjectMember.user_id, ProjectMember.role).where(
            ProjectMember.project_id == project_id
        )
    )
    return dict(rows.tuples().all())


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["decline", "withdraw"])
async def test_join_request_gets_one_answer(
    real_db_session: AsyncSession, project_id: UUID, other: str
) -> None:
    request = JoinRequest(project_id=project_id, user_id="joiner", message="Hello")
    real_db_session.add(request)
    await real_db_session.commit()
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)
    async with sessions() as a, sessions() as b:
        rival = JoinRequestService(b)
        results = await _together(
            (a, JoinRequestService(a).approve_request(project_id, request.id, ACTION, OWNER)),
            (
                b,
                rival.decline_request(project_id, request.id, ACTION, OWNER)
                if other == "decline"
                else rival.withdraw_request(project_id, request.id, JOINER),
            ),
        )

    refused = [result for result in results if isinstance(result, HTTPException)]
    assert [error.status_code for error in refused] == [400]
    joined = "joiner" in await _roles(real_db_session, project_id)
    await real_db_session.refresh(request)
    assert joined is (request.status == "approved")


@pytest.mark.asyncio
async def test_approval_completes_for_someone_already_added(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    request = JoinRequest(project_id=project_id, user_id="admin-a", message="Hello")
    real_db_session.add(request)
    await real_db_session.commit()

    response = await JoinRequestService(real_db_session).approve_request(
        project_id, request.id, ACTION, OWNER
    )

    assert response.status == "approved"
    assert (await _roles(real_db_session, project_id))["admin-a"] == "admin"


@pytest.mark.asyncio
async def test_adding_one_person_twice_is_refused_not_a_crash(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)
    member = MemberCreate(user_id="newcomer", role="editor")
    async with sessions() as a, sessions() as b:
        results = await _together(
            (a, ProjectService(a, MagicMock()).add_member(project_id, member, OWNER)),
            (b, ProjectService(b, MagicMock()).add_member(project_id, member, OWNER)),
        )

    refused = [result for result in results if isinstance(result, Exception)]
    assert [getattr(error, "status_code", error) for error in refused] == [400]


@pytest.mark.asyncio
async def test_two_transfers_leave_one_owner(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)
    async with sessions() as a, sessions() as b:
        results = await _together(
            *(
                (
                    db,
                    ProjectService(db, MagicMock()).transfer_ownership(
                        project_id, TransferOwnership(new_owner_id=heir), OWNER
                    ),
                )
                for db, heir in ((a, "admin-a"), (b, "admin-b"))
            )
        )

    refused = [result for result in results if isinstance(result, HTTPException)]
    assert [error.status_code for error in refused] == [403]
    roles = await _roles(real_db_session, project_id)
    project = await real_db_session.get(Project, project_id, populate_existing=True)
    assert project is not None
    assert [user for user, role in roles.items() if role == "owner"] == [project.owner_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["demote", "remove"])
async def test_incoming_owner_cannot_be_changed_meanwhile(
    real_db_session: AsyncSession, project_id: UUID, change: str
) -> None:
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)
    async with sessions() as a, sessions() as b:
        service = ProjectService(b, MagicMock())
        await _together(
            (
                a,
                ProjectService(a, MagicMock()).transfer_ownership(
                    project_id, TransferOwnership(new_owner_id="admin-a"), OWNER
                ),
            ),
            (
                b,
                service.update_member(project_id, "admin-a", MemberUpdate(role="viewer"), OWNER)
                if change == "demote"
                else service.remove_member(project_id, "admin-a", OWNER),
            ),
        )

    roles = await _roles(real_db_session, project_id)
    project = await real_db_session.get(Project, project_id, populate_existing=True)
    assert project is not None
    assert roles.get(project.owner_id) == "owner"
