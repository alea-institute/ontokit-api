"""HTTP proof, with real PostgreSQL, that a null choice leaves the commit identity alone."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.api.routes import user_settings
from ontokit.core.auth import CurrentUser, get_current_user
from ontokit.core.database import get_db
from ontokit.models.user_commit_identity import UserCommitIdentity


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [None, True])
async def test_null_leaves_the_choice_unchanged(
    real_db_session: AsyncSession, stored: bool | None
) -> None:
    user = CurrentUser(id=f"writer-{uuid4().hex}", name="Writer", email="writer@example.test")
    if stored is not None:
        real_db_session.add(
            UserCommitIdentity(
                user_id=user.id, commit_email="w@example.test", use_verified_email=stored
            )
        )
        await real_db_session.commit()
    sessions = async_sessionmaker(real_db_session.bind, expire_on_commit=False)

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    app = FastAPI()
    app.include_router(user_settings.router, prefix="/users")
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            response = await client.patch(
                "/users/me/commit-identity", json={"use_verified_email": None}
            )
    finally:
        await real_db_session.execute(
            delete(UserCommitIdentity).where(UserCommitIdentity.user_id == user.id)
        )
        await real_db_session.commit()

    assert response.status_code == 200, response.text
    assert response.json()["use_verified_email"] is bool(stored)
