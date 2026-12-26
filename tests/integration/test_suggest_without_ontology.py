"""Suggesting on a project that has no ontology yet, with real PostgreSQL and git."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.core.config import settings
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.services.suggestion_service import SuggestionService

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
@pytest.mark.parametrize("anonymous", [False, True], ids=["member", "anonymous"])
async def test_a_project_without_an_ontology_says_so(
    real_db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    anonymous: bool,
) -> None:
    monkeypatch.setattr(settings, "secret_key", "synthetic-test-secret")
    db, project_id = real_db_session, uuid4()
    db.add(Project(id=project_id, name="Empty", owner_id="owner", is_public=True))
    await db.flush()
    db.add(ProjectMember(project_id=project_id, user_id="owner", role="owner"))
    await db.commit()
    service = SuggestionService(db, BareGitRepositoryService(str(tmp_path)))
    try:
        with pytest.raises(HTTPException) as refused:
            if anonymous:
                await service.create_anonymous_session(project_id, "192.0.2.1")
            else:
                await service.create_session(project_id, CurrentUser(id="owner", name="Owner"))

        assert refused.value.status_code == 400
        assert refused.value.detail == "Project does not have an ontology file"
        kept = select(func.count()).where(SuggestionSession.project_id == project_id)
        assert await db.scalar(kept) == 0
    finally:
        await db.rollback()
        await db.execute(delete(Project).where(Project.id == project_id))
        await db.commit()
