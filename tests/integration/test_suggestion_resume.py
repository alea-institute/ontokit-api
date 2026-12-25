"""PostgreSQL and git proofs that returning to a suggestion yields a working session."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.core.beacon_token import verify_beacon_token
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project, ProjectMember
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.schemas.suggestion import SuggestionBeaconRequest, SuggestionSaveRequest
from ontokit.services.suggestion_service import SuggestionService

EDITOR = CurrentUser(id="editor", name="Editor", email="editor@example.test", roles=[])
TURTLE = "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n<urn:test> a owl:Ontology .\n"


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    project = Project(
        id=result, name="Lost branch", owner_id="owner", source_file_path="p/ontology.ttl"
    )
    project.members = [ProjectMember(user_id="editor", role="editor")]
    real_db_session.add(project)
    await real_db_session.commit()
    try:
        yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == result))
        await real_db_session.commit()


@pytest.fixture
def service(
    real_db_session: AsyncSession,
    project_id: UUID,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> SuggestionService:
    monkeypatch.setattr("ontokit.core.beacon_token.settings.secret_key", "synthetic-test-key-only")
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, TURTLE.encode(), "ontology.ttl")
    result = SuggestionService(real_db_session, git)
    result._enqueue_branch_refresh = AsyncMock()  # type: ignore[method-assign]
    return result


def _edit() -> SuggestionSaveRequest:
    return SuggestionSaveRequest(
        content=TURTLE + "# edit\n", entity_iri="urn:test", entity_label="Test"
    )


@pytest.mark.asyncio
async def test_saving_says_that_the_branch_is_gone(
    service: SuggestionService, project_id: UUID
) -> None:
    session = await service.create_session(project_id, EDITOR)
    await service.save(project_id, session.session_id, _edit(), EDITOR)
    service.git_service.delete_branch(project_id, session.branch, force=True)

    with pytest.raises(HTTPException) as refused:
        await service.save(project_id, session.session_id, _edit(), EDITOR)

    assert refused.value.status_code == 409
    # The final save on page unload has nobody to tell, so it stays quiet.
    await service.beacon_save(
        project_id,
        SuggestionBeaconRequest(session_id=session.session_id, content=TURTLE),
        session.beacon_token,
    )
    assert [branch.name for branch in service.git_service.list_branches(project_id)] == ["main"]


@pytest.mark.asyncio
async def test_starting_again_replaces_the_lost_session(
    service: SuggestionService, project_id: UUID
) -> None:
    lost = await service.create_session(project_id, EDITOR)
    service.git_service.delete_branch(project_id, lost.branch, force=True)

    fresh = await service.create_session(project_id, EDITOR)
    saved = await service.save(project_id, fresh.session_id, _edit(), EDITOR)

    assert saved.branch == fresh.branch != lost.branch
    rows = await service.db.execute(
        select(SuggestionSession.session_id, SuggestionSession.status).where(
            SuggestionSession.project_id == project_id
        )
    )
    assert dict(rows.tuples().all()) == {
        lost.session_id: "discarded",
        fresh.session_id: "active",
    }


@pytest.mark.asyncio
async def test_returning_to_a_session_renews_its_token(
    service: SuggestionService, project_id: UUID
) -> None:
    """The token expires after two hours, but a session can stay open longer."""
    with patch("ontokit.core.beacon_token.time.time", return_value=time.time() - 10_800):
        first = await service.create_session(project_id, EDITOR)
    assert verify_beacon_token(first.beacon_token) is None

    again = await service.create_session(project_id, EDITOR)

    assert again.session_id == first.session_id
    assert verify_beacon_token(again.beacon_token) == first.session_id
