"""One project's database error does not end the normalization sweep."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit import worker
from ontokit.models.project import Project

from .conftest import needs_db

pytestmark = needs_db


@pytest_asyncio.fixture
async def project_ids(real_db_session: AsyncSession) -> AsyncGenerator[list[UUID], None]:
    ids = [uuid4() for _ in range(3)]
    for project_id in ids:
        real_db_session.add(
            Project(
                id=project_id, name="Sweep", owner_id="owner", source_file_path=f"{project_id}.ttl"
            )
        )
    await real_db_session.commit()
    yield ids
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id.in_(ids)))
    await real_db_session.commit()


async def test_projects_after_a_database_error_are_still_checked(
    real_db_session: AsyncSession, project_ids: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    failed: list[UUID] = []

    async def check(_service: object, project: Project) -> dict[str, Any]:
        if project.id in project_ids and not failed:
            failed.append(project.id)
            await real_db_session.execute(text("SELECT 1 / 0"))
        await real_db_session.execute(text("SELECT 1"))
        return {"needs_normalization": bool(project.source_file_path)}

    monkeypatch.setattr(worker, "get_storage_service", MagicMock())
    monkeypatch.setattr(worker.NormalizationService, "check_normalization_status", check)
    real_db_session.expunge_all()

    result = await worker.check_all_projects_normalization(
        {"db": real_db_session, "redis": AsyncMock()}
    )

    checked = set(result["project_ids"])
    assert {str(i) for i in project_ids} - checked == {str(i) for i in failed}
    assert len(failed) == 1
