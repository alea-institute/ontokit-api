"""PostgreSQL and git proofs that saving never parses an ontology on the event loop.

A large ontology takes seconds to parse. On the event loop, that freezes every
other request to the same process.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from rdflib import Graph
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.notification import Notification
from ontokit.models.project import Project, ProjectMember
from ontokit.models.suggestion_session import SuggestionSession
from ontokit.schemas.project import ProjectUpdate
from ontokit.schemas.suggestion import SuggestionSaveRequest, SuggestionSubmitRequest
from ontokit.services import suggestion_service
from ontokit.services.project_service import ProjectService
from ontokit.services.pull_request_service import PullRequestService
from ontokit.services.storage import StorageService
from ontokit.services.suggestion_service import SuggestionService

ONTOLOGY = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix dc: <http://purl.org/dc/elements/1.1/> .
<http://example.test/o> a owl:Ontology ; dc:title "Before" .
<http://example.test/o#A> a owl:Class .
"""
OWNER = CurrentUser(id="owner", name="Owner", email="owner@example.test")
WRITER = CurrentUser(id="writer", name="Writer", email="writer@example.test")


@pytest.fixture
def on_loop(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Record, for every parse, whether it ran on an event loop's thread."""
    seen: list[bool] = []
    parse = Graph.parse

    def recording(self: Graph, *args: Any, **kwargs: Any) -> Graph:
        try:
            asyncio.get_running_loop()
            seen.append(True)
        except RuntimeError:
            seen.append(False)
        return parse(self, *args, **kwargs)

    monkeypatch.setattr(Graph, "parse", recording)
    return seen


@pytest_asyncio.fixture
async def project(
    real_db_session: AsyncSession, tmp_path: Path
) -> AsyncIterator[tuple[UUID, BareGitRepositoryService]]:
    project_id, db = uuid4(), real_db_session
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project_id, ONTOLOGY.encode(), "ontology.ttl")
    db.add(
        Project(
            id=project_id,
            name="Before",
            owner_id="owner",
            source_file_path=f"bucket/projects/{project_id}/ontology.ttl",
        )
    )
    await db.flush()
    db.add_all(
        [
            ProjectMember(project_id=project_id, user_id="owner", role="owner"),
            ProjectMember(project_id=project_id, user_id="writer", role="editor"),
        ]
    )
    await db.commit()
    try:
        with patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)):
            yield project_id, git
    finally:
        await db.rollback()
        await db.execute(delete(Notification).where(Notification.project_id == project_id))
        await db.execute(delete(Project).where(Project.id == project_id))
        await db.commit()


@pytest.mark.asyncio
async def test_rename_parses_off_the_loop(
    real_db_session: AsyncSession,
    project: tuple[UUID, BareGitRepositoryService],
    on_loop: list[bool],
) -> None:
    project_id, git = project

    await ProjectService(real_db_session, git).update(
        project_id, ProjectUpdate(name="After"), OWNER, AsyncMock(spec=StorageService)
    )

    assert on_loop and not any(on_loop)
    assert '"After"' in git.get_file_at_version(project_id, "ontology.ttl", "main")


@pytest.mark.asyncio
async def test_suggestion_parses_off_the_loop(
    real_db_session: AsyncSession,
    project: tuple[UUID, BareGitRepositoryService],
    on_loop: list[bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id, git = project
    db = real_db_session
    monkeypatch.setattr(
        suggestion_service, "get_pull_request_service", lambda db: PullRequestService(db, git)
    )
    branch, session_id = "suggest/loop", f"s-{project_id.hex}"
    git.create_branch(project_id, branch, "main")
    db.add(
        SuggestionSession(
            project_id=project_id,
            user_id="writer",
            session_id=session_id,
            branch=branch,
            beacon_token="synthetic-test-token",
            status="active",
        )
    )
    await db.commit()
    service = SuggestionService(db, git)
    edited = ONTOLOGY + '<http://example.test/o#A> dc:description "Edited" .\n'

    await service.save(
        project_id,
        session_id,
        SuggestionSaveRequest(
            content=edited, entity_iri="http://example.test/o#A", entity_label="A"
        ),
        WRITER,
    )
    saved = len(on_loop)
    await service.submit(project_id, session_id, SuggestionSubmitRequest(summary="Edit"), WRITER)

    assert 0 < saved < len(on_loop)
    assert not any(on_loop)
    assert git.get_file_at_version(project_id, "ontology.ttl", branch) == edited
    status = await db.scalar(
        select(SuggestionSession.status).where(SuggestionSession.project_id == project_id)
    )
    assert status == "submitted"
