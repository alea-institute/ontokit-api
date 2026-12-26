"""Parsing a whole ontology must not stop the process that does it.

A blocked worker could not connect to Redis for its other jobs, which then failed with
"Timeout connecting to server". A blocked API answered nobody during an import.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project
from ontokit.services.normalization_service import NormalizationService
from ontokit.services.ontology_extractor import OntologyMetadataExtractor
from ontokit.services.project_service import ProjectService

pytestmark = pytest.mark.integration

ONTOLOGY = b"""@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix unused: <urn:unused#> .
<urn:onto> a owl:Ontology .
"""


@pytest.fixture
def parses(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Record for each parse whether the event loop answered while it ran."""
    loop_answered: list[bool] = []
    loop = asyncio.get_event_loop()

    def watched(original: Callable[..., Any]) -> Callable[..., Any]:
        def parse(*args: Any, **kwargs: Any) -> Any:
            answer = threading.Event()
            loop.call_soon_threadsafe(answer.set)
            loop_answered.append(answer.wait(timeout=2))
            return original(*args, **kwargs)

        return parse

    for name in ("extract_metadata", "normalize_to_turtle"):
        monkeypatch.setattr(
            OntologyMetadataExtractor, name, watched(getattr(OntologyMetadataExtractor, name))
        )
    return loop_answered


@pytest_asyncio.fixture
async def owner(real_db_session: AsyncSession) -> AsyncIterator[CurrentUser]:
    user = CurrentUser(id=f"owner-{uuid4()}", name="Owner", email=None, roles=[])
    yield user
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.owner_id == user.id))
    await real_db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("task", ["check", "preview", "normalize"])
async def test_normalization(
    real_db_session: AsyncSession,
    owner: CurrentUser,
    parses: list[bool],
    tmp_path: Path,
    task: str,
) -> None:
    project = Project(
        id=uuid4(), name="Large", owner_id=owner.id, source_file_path="projects/ontology.ttl"
    )
    real_db_session.add(project)
    await real_db_session.commit()
    git = BareGitRepositoryService(str(tmp_path))
    git.initialize_repository(project.id, ONTOLOGY, "ontology.ttl")
    storage = MagicMock(upload_file=AsyncMock())
    service = NormalizationService(real_db_session, storage, git)

    if task == "check":
        assert (await service.check_normalization_status(project))["error"] is None
    else:
        await service.run_normalization(project, dry_run=task == "preview")

    assert parses
    assert all(parses)


@pytest.mark.asyncio
async def test_import(
    real_db_session: AsyncSession, owner: CurrentUser, parses: list[bool], tmp_path: Path
) -> None:
    storage = MagicMock(upload_file=AsyncMock(return_value="projects/ontology.ttl"))
    service = ProjectService(real_db_session, BareGitRepositoryService(str(tmp_path)))

    await service.create_from_import(ONTOLOGY, "ontology.ttl", True, owner, storage, "Large")

    assert len(parses) == 2
    assert all(parses)
