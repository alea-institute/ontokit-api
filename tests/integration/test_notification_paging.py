"""HTTP proof, with real PostgreSQL, that every notification can be reached."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.api.routes import notifications
from ontokit.core.auth import CurrentUser, get_current_user
from ontokit.core.database import get_db
from ontokit.models.notification import Notification


@pytest.mark.asyncio
@pytest.mark.parametrize("unread_only", [False, True])
async def test_pages_reach_every_notification_once(
    real_db_session: AsyncSession, unread_only: bool
) -> None:
    user = CurrentUser(id=f"reader-{uuid4().hex}", name="Reader", email="r@example.test")
    # One statement stamps many rows with the same time, as a notified team's rows are.
    moment = datetime.now(UTC)
    real_db_session.add_all(
        Notification(user_id=user.id, type="t", title=f"n{index}", created_at=moment, is_read=False)
        for index in range(130)
    )
    await real_db_session.commit()
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    app = FastAPI()
    app.include_router(notifications.router, prefix="/notifications")
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            pages = [
                (
                    await client.get(
                        "/notifications", params={"skip": skip, "unread_only": unread_only}
                    )
                ).json()
                for skip in (0, 100)
            ]
    finally:
        await real_db_session.execute(delete(Notification).where(Notification.user_id == user.id))
        await real_db_session.commit()

    seen = [item["id"] for page in pages for item in page["items"]]
    assert [page["total"] for page in pages] == [130, 130]
    assert [len(page["items"]) for page in pages] == [100, 30]
    assert len(set(seen)) == 130
