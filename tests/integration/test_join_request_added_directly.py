"""PostgreSQL proofs that adding someone directly also answers their join request."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.core.auth import CurrentUser
from ontokit.models.join_request import JoinRequest
from ontokit.models.notification import Notification
from ontokit.models.project import Project, ProjectMember
from ontokit.schemas.join_request import JoinRequestAction, JoinRequestCreate
from ontokit.schemas.project import MemberCreate
from ontokit.services.join_request_service import JoinRequestService
from ontokit.services.project_service import ProjectService

OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test", roles=[])
JOINER = CurrentUser(id="joiner", name="Joiner", email="joiner@example.test", roles=[])
EDITOR = MemberCreate(user_id="joiner", role="editor")
ACTION = JoinRequestAction(response_message=None)


@pytest_asyncio.fixture
async def project_id(
    real_db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[UUID]:
    directory = MagicMock(
        get_user_info=AsyncMock(return_value=None), get_users_info=AsyncMock(return_value={})
    )
    monkeypatch.setattr("ontokit.services.user_service.get_user_service", lambda: directory)
    monkeypatch.setattr("ontokit.services.join_request_service.get_user_service", lambda: directory)
    result = uuid4()
    project = Project(id=result, name="Team", owner_id="owner", is_public=True)
    project.members = [ProjectMember(user_id="owner", role="owner")]
    real_db_session.add(project)
    await real_db_session.commit()
    yield result
    await real_db_session.rollback()
    await real_db_session.execute(delete(Notification).where(Notification.project_id == result))
    await real_db_session.execute(delete(Project).where(Project.id == result))
    await real_db_session.commit()


async def _ask(db: AsyncSession, project_id: UUID) -> UUID:
    message = JoinRequestCreate(message="Please let me in")
    return (await JoinRequestService(db).create_request(project_id, message, JOINER)).id


async def _told(db: AsyncSession, project_id: UUID) -> list[str]:
    titles = await db.scalars(
        select(Notification.title).where(
            Notification.project_id == project_id, Notification.user_id == "joiner"
        )
    )
    return list(titles)


@pytest.mark.asyncio
async def test_adding_the_person_approves_their_request(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    db = real_db_session
    request_id = await _ask(db, project_id)

    await ProjectService(db).add_member(project_id, EDITOR, OWNER)

    assert (await JoinRequestService(db).list_requests(project_id, OWNER)).total == 0
    request = await db.get(JoinRequest, request_id, populate_existing=True)
    assert request is not None
    assert (request.status, request.responded_by) == ("approved", "owner")
    assert request.responded_at is not None
    assert await _told(db, project_id) == ["Your request to join Team was approved"]


@pytest.mark.asyncio
async def test_old_request_cannot_bring_back_someone_who_left(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    db = real_db_session
    request_id = await _ask(db, project_id)
    await ProjectService(db).add_member(project_id, EDITOR, OWNER)
    await ProjectService(db).remove_member(project_id, "joiner", JOINER)

    with pytest.raises(HTTPException) as refused:
        await JoinRequestService(db).approve_request(project_id, request_id, ACTION, OWNER)

    assert refused.value.status_code == 400
    members = await db.scalars(
        select(ProjectMember.user_id).where(ProjectMember.project_id == project_id)
    )
    assert list(members) == ["owner"]
    # The person can still ask again.
    assert await _ask(db, project_id) != request_id


@pytest.mark.asyncio
async def test_an_answered_request_stays_as_it_was(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    db = real_db_session
    request_id = await _ask(db, project_id)
    await JoinRequestService(db).decline_request(project_id, request_id, ACTION, OWNER)

    await ProjectService(db).add_member(project_id, EDITOR, OWNER)

    request = await db.get(JoinRequest, request_id, populate_existing=True)
    assert request is not None and request.status == "declined"
    assert await _told(db, project_id) == ["Your request to join Team was declined"]


@pytest.mark.asyncio
async def test_adding_waits_for_an_approval_in_progress(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    """Both lock the request before they add the member, so neither can deadlock."""
    request_id = await _ask(real_db_session, project_id)
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)
    async with sessions() as approving, sessions() as adding:
        await JoinRequestService(approving)._get_request_for_answer(project_id, request_id)
        add = asyncio.create_task(ProjectService(adding).add_member(project_id, EDITOR, OWNER))
        for _ in range(200):
            waiting = await real_db_session.scalar(
                text("select count(*) from pg_locks where not granted")
            )
            if waiting or add.done():
                break
            await asyncio.sleep(0.01)
        assert not add.done()

        await JoinRequestService(approving).approve_request(project_id, request_id, ACTION, OWNER)
        with pytest.raises(HTTPException) as refused:
            await add
        assert refused.value.status_code == 400

    assert await _told(real_db_session, project_id) == ["Your request to join Team was approved"]
