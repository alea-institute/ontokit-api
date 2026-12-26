"""PostgreSQL and git proofs that two open tabs cannot overwrite each other's suggestion."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.main import app
from ontokit.models.project import Project, ProjectMember
from ontokit.schemas.suggestion import SuggestionBeaconRequest, SuggestionSaveRequest
from ontokit.services.suggestion_service import SuggestionService

EDITOR = CurrentUser(id="editor", name="Editor", email="editor@example.test", roles=[])
TURTLE = "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n<urn:test> a owl:Ontology .\n"


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    project = Project(
        id=result,
        name="Two tabs",
        owner_id="owner",
        source_file_path="p/ontology.ttl",
        is_public=True,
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


def _edit(line: str, base: str | None) -> SuggestionSaveRequest:
    return SuggestionSaveRequest(
        content=f"{TURTLE}# {line}\n",
        entity_iri="urn:test",
        entity_label="Test",
        base_revision=base,
    )


def _state(service: SuggestionService, project_id: UUID, branch: str) -> tuple[str, str]:
    """Return the branch's head and its file."""
    head = service.git_service.get_repository(project_id).get_branch_commit_hash(branch)
    content = service.git_service.get_file_from_branch(project_id, branch, "ontology.ttl")
    return head, content.decode() if isinstance(content, bytes) else content


@pytest.mark.asyncio
async def test_second_tab_is_told_instead_of_overwriting_the_first(
    service: SuggestionService, project_id: UUID
) -> None:
    first = await service.create_session(project_id, EDITOR)
    second = await service.create_session(project_id, EDITOR)
    assert first.session_id == second.session_id
    base, _ = _state(service, project_id, first.branch)
    saved = await service.save(project_id, first.session_id, _edit("first", base), EDITOR)

    with pytest.raises(HTTPException) as refused:
        await service.save(project_id, first.session_id, _edit("second", base.upper()), EDITOR)

    assert refused.value.status_code == 409
    assert refused.value.detail == {
        "code": "SOURCE_REVISION_CONFLICT",
        "message": "This suggestion changed after you loaded it; reload before saving.",
        "base_revision": base,
        "current_revision": saved.commit_hash,
        "branch": first.branch,
    }
    head, content = _state(service, project_id, first.branch)
    assert (head, "# first" in content) == (saved.commit_hash, True)

    # Each save hands over the base for the next one.
    again = await service.save(
        project_id, first.session_id, _edit("again", saved.commit_hash), EDITOR
    )
    assert again.changes_count == 2


@pytest.mark.asyncio
async def test_closing_an_old_tab_keeps_the_newer_edit(
    service: SuggestionService, project_id: UUID
) -> None:
    session = await service.create_session(project_id, EDITOR)
    base, _ = _state(service, project_id, session.branch)
    saved = await service.save(project_id, session.session_id, _edit("first", base), EDITOR)

    async def close_tab(line: str, base_revision: str) -> None:
        flush = SuggestionBeaconRequest(
            session_id=session.session_id,
            content=f"{TURTLE}# {line}\n",
            base_revision=base_revision,
        )
        await service.beacon_save(project_id, flush, session.beacon_token)

    await close_tab("old tab", base)
    assert _state(service, project_id, session.branch)[0] == saved.commit_hash

    await close_tab("current tab", saved.commit_hash)
    assert "# current tab" in _state(service, project_id, session.branch)[1]


@pytest.mark.asyncio
async def test_anonymous_tabs_are_guarded_too(service: SuggestionService, project_id: UUID) -> None:
    session = await service.create_anonymous_session(project_id, f"ip-{uuid4().hex}")
    base, _ = _state(service, project_id, session.branch)
    token_session = session.session_id
    await service.save_anonymous(project_id, token_session, _edit("first", base), token_session)

    with pytest.raises(HTTPException) as refused:
        await service.save_anonymous(
            project_id, token_session, _edit("second", base), token_session
        )

    assert refused.value.status_code == 409


@pytest.mark.asyncio
async def test_a_client_without_a_base_saves_as_before(
    service: SuggestionService, project_id: UUID
) -> None:
    session = await service.create_session(project_id, EDITOR)

    await service.save(project_id, session.session_id, _edit("first", None), EDITOR)
    await service.save(project_id, session.session_id, _edit("second", None), EDITOR)

    assert "# second" in _state(service, project_id, session.branch)[1]


def test_base_must_be_a_full_commit_hash() -> None:
    with pytest.raises(ValidationError):
        _edit("x", "main")


def test_api_description_lists_the_conflict() -> None:
    paths = app.openapi()["paths"]
    for path in (
        "/api/v1/projects/{project_id}/suggestions/sessions/{session_id}/save",
        "/api/v1/projects/{project_id}/suggestions/anonymous/sessions/{session_id}/save",
    ):
        assert "409" in paths[path]["put"]["responses"]
