"""PostgreSQL proofs that activity counts give each person, entity, and day one row."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.change_event import EntityChangeEvent
from ontokit.models.project import Project
from ontokit.services.change_event_service import ChangeEventService

IRI = "http://example.test/o#Thing"
YESTERDAY = datetime.now(UTC).replace(hour=0, minute=30, second=0, microsecond=0) - timedelta(
    days=1
)


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    real_db_session.add(Project(id=result, name="Activity", owner_id="owner"))
    await real_db_session.commit()
    try:
        yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == result))
        await real_db_session.commit()


async def _add(db: AsyncSession, project_id: UUID, minute: int, **values: object) -> None:
    db.add(
        EntityChangeEvent(
            **{
                "project_id": project_id,
                "branch": "main",
                "entity_iri": IRI,
                "entity_type": "class",
                "event_type": "update",
                "user_id": "ann",
                "user_name": "Ann",
                "changed_fields": [],
                "created_at": YESTERDAY + timedelta(minutes=minute),
                **values,
            }
        )
    )
    await db.commit()


@pytest.mark.asyncio
async def test_renamed_person_is_one_editor_and_one_contributor(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    await _add(real_db_session, project_id, 0, user_name="Ann Old", event_type="create")
    await _add(real_db_session, project_id, 1, user_name="Ann New")
    await _add(real_db_session, project_id, 2, user_name=None, event_type="delete")
    await _add(real_db_session, project_id, 3, user_id="bob", user_name="Bob")
    await _add(real_db_session, project_id, 4, user_id="bob", user_name="Bob")
    service = ChangeEventService(real_db_session)

    activity = await service.get_activity(project_id)
    contributors = await service.get_contributors(project_id)

    assert [(e.user_id, e.user_name, e.edit_count) for e in activity.top_editors] == [
        ("ann", "Ann New", 3),
        ("bob", "Bob", 2),
    ]
    assert [
        (c.user_id, c.user_name, c.create_count, c.update_count, c.delete_count, c.total_count)
        for c in contributors
    ] == [("ann", "Ann New", 1, 1, 1, 3), ("bob", "Bob", 0, 2, 0, 2)]


@pytest.mark.asyncio
async def test_retyped_entity_is_one_hot_entity(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    await _add(real_db_session, project_id, 0, entity_type="individual")
    await _add(real_db_session, project_id, 1, entity_type="class", user_id="bob")

    hot = await ChangeEventService(real_db_session).get_hot_entities(project_id)

    assert [(h.entity_iri, h.entity_type, h.edit_count, h.editor_count) for h in hot] == [
        (IRI, "class", 2, 2)
    ]


@pytest.mark.asyncio
async def test_days_are_utc_whatever_the_database_time_zone(
    real_db_session: AsyncSession, project_id: UUID
) -> None:
    await _add(real_db_session, project_id, 0)
    await real_db_session.execute(text("SET TIME ZONE 'America/Chicago'"))

    activity = await ChangeEventService(real_db_session).get_activity(project_id)

    assert [(day.date, day.count) for day in activity.daily_counts] == [
        (YESTERDAY.strftime("%Y-%m-%d"), 1)
    ]


@pytest.mark.asyncio
async def test_ties_keep_one_order(real_db_session: AsyncSession, project_id: UUID) -> None:
    for name in ("d", "b", "c", "a"):
        await _add(real_db_session, project_id, 0, user_id=name, entity_iri=f"{IRI}/{name}")
    service = ChangeEventService(real_db_session)

    assert [c.user_id for c in await service.get_contributors(project_id)] == ["a", "b", "c", "d"]
    assert [h.entity_iri[-1] for h in await service.get_hot_entities(project_id, 2)] == ["a", "b"]
