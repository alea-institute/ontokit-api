"""HTTP proof, with real PostgreSQL and git, that a source save keeps the event loop free.

Reading or comparing a large ontology takes seconds. On the event loop, that freezes
every other request to the same process.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from rdflib import Graph
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.api.routes import projects
from ontokit.core.auth import CurrentUser, get_current_user
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.change_event import EntityChangeEvent
from ontokit.models.project import Project, ProjectMember
from ontokit.services.ontology import OntologyService

NS = "http://example.test/o#"
HEADER = f"""@prefix : <{NS}> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
:Same a owl:Class ; rdfs:label "Same" .
"""
BEFORE = (
    HEADER
    + """:Gone a owl:Class ; rdfs:label "Gone" .
:Named a owl:Class ; rdfs:label "Old" .
:Moved a owl:Class .
"""
)
AFTER = (
    HEADER
    + """:New a owl:Class ; rdfs:label "New" .
:Named a owl:Class ; rdfs:label "Fresh" .
:Moved a owl:Class ; rdfs:subClassOf :Same .
"""
)


@pytest.mark.asyncio
async def test_source_save_reads_and_compares_off_the_loop(
    real_db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project_id = real_db_session, uuid4()
    git = BareGitRepositoryService(str(tmp_path))
    head = git.initialize_repository(project_id, BEFORE.encode(), "ontology.ttl").hash
    project = Project(
        id=project_id,
        name="Loop",
        owner_id="owner",
        source_file_path=f"projects/{project_id}/ontology.ttl",
    )
    project.members.append(ProjectMember(user_id="owner", role="owner"))
    db.add(project)
    await db.commit()
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)
    ontology = OntologyService()

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session

    app = FastAPI()
    app.include_router(projects.router, prefix="/projects")
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[projects.get_git] = lambda: git
    app.dependency_overrides[projects.get_storage] = lambda: AsyncMock()
    app.dependency_overrides[projects.get_ontology] = lambda: ontology
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(id="owner", name="Owner")

    seen: dict[str, list[bool]] = {}

    def record(name: str) -> None:
        original: Callable[..., Any] = getattr(Graph, name)

        def recording(self: Graph, *args: Any, **kwargs: Any) -> Any:
            try:
                asyncio.get_running_loop()
                on_loop = True
            except RuntimeError:
                on_loop = False
            seen.setdefault(name, []).append(on_loop)
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Graph, name, recording)

    record("parse")
    record("subjects")  # every scan of a whole graph starts here

    try:
        with patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.put(
                    f"/projects/{project_id}/source",
                    json={"content": AFTER, "commit_message": "Edit", "base_revision": head},
                )
        assert response.status_code == 200, response.text
        assert not any(on_loop for calls in seen.values() for on_loop in calls)
        # The posted text and the previous revision, once each.
        assert len(seen["parse"]) == 2
        assert ontology.is_loaded(project_id, "main", response.json()["commit_hash"])

        events = await db.execute(
            select(
                EntityChangeEvent.entity_iri,
                EntityChangeEvent.event_type,
                EntityChangeEvent.old_values,
                EntityChangeEvent.new_values,
            ).where(EntityChangeEvent.project_id == project_id)
        )
        found = {iri.removeprefix(NS): (kind, old, new) for iri, kind, old, new in events}
        assert {name: event[0] for name, event in found.items()} == {
            "New": "create",
            "Gone": "delete",
            "Named": "rename",
            "Moved": "reparent",
        }
        assert found["Named"][1:] == ({"labels": ["Old"]}, {"labels": ["Fresh"]})
        assert found["New"][2]["labels"] == ["New"]
        assert found["Gone"][1]["labels"] == ["Gone"]
    finally:
        await db.rollback()
        await db.execute(delete(Project).where(Project.id == project_id))
        await db.commit()
