"""An import that cannot become Turtle is refused, and leaves nothing behind."""

from __future__ import annotations

import codecs
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from rdflib import Graph
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.auth import CurrentUser
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project
from ontokit.services.project_service import ProjectService
from ontokit.services.storage import StorageService

SPACE_IN_IRI = b"""<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
 xmlns:owl="http://www.w3.org/2002/07/owl#">
 <owl:Class rdf:about="http://example.test/Guide Dog"/></rdf:RDF>"""
RULE = b"""@prefix owl: <http://www.w3.org/2002/07/owl#> .
{ ?x a owl:Class } => { ?x a owl:Thing } ."""
SPACE_IN_TURTLE = b"""@prefix owl: <http://www.w3.org/2002/07/owl#> .
<http://example.test/Guide Dog> a owl:Class ."""


async def _create(
    db: AsyncSession, git: BareGitRepositoryService, source: str, filename: str, content: bytes
) -> tuple[str, AsyncMock]:
    owner = f"owner-{uuid4().hex}"
    storage = AsyncMock(spec=StorageService)
    storage.upload_file.return_value = "bucket/projects/x/ontology.ttl"
    service = ProjectService(db, git)
    user = CurrentUser(id=owner, name="Owner", email="owner@example.test")
    with (
        patch("ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=None)),
        patch.object(git, "clone_from_github", side_effect=OSError("clone")),
    ):
        if source == "upload":
            await service.create_from_import(content, filename, True, user, storage)
        else:
            await service.create_from_github(
                file_content=content,
                filename=filename,
                repo_owner="example",
                repo_name="ontology",
                ontology_file_path=filename,
                turtle_file_path="ontology.ttl",
                default_branch="main",
                is_public=True,
                owner=user,
                storage=storage,
                github_token="",
            )
    return owner, storage


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["upload", "github"])
@pytest.mark.parametrize(
    ("filename", "content", "named"),
    [("o.owl", SPACE_IN_IRI, "http://example.test/Guide Dog"), ("o.n3", RULE, "Bad syntax")],
    ids=["space-in-iri", "n3-rule"],
)
async def test_content_that_turtle_cannot_hold_answers_422(
    real_db_session: AsyncSession,
    tmp_path: Path,
    source: str,
    filename: str,
    content: bytes,
    named: str,
) -> None:
    git = BareGitRepositoryService(str(tmp_path))

    with pytest.raises(HTTPException) as refused:
        await _create(real_db_session, git, source, filename, content)

    assert refused.value.status_code == 422
    assert refused.value.detail.startswith("Turtle cannot hold this ontology: ")
    assert named in refused.value.detail
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["upload", "github"])
@pytest.mark.parametrize(
    "content",
    [
        SPACE_IN_TURTLE,
        codecs.BOM_UTF8 + SPACE_IN_TURTLE,
        SPACE_IN_TURTLE.decode().encode("utf-16"),
    ],
    ids=["plain", "utf-8-mark", "utf-16"],
)
async def test_turtle_file_is_kept_as_it_is(
    real_db_session: AsyncSession, tmp_path: Path, source: str, content: bytes
) -> None:
    """The person can open such a file and correct it in the source editor."""
    db, git = real_db_session, BareGitRepositoryService(str(tmp_path))

    owner, storage = await _create(db, git, source, "o.ttl", content)

    try:
        (project_id,) = (
            await db.scalars(select(Project.id).where(Project.owner_id == owner))
        ).all()
        assert git.repository_exists(project_id)
        committed = git.get_file_from_branch(project_id, "main", "ontology.ttl")
        assert committed == SPACE_IN_TURTLE
        Graph().parse(data=committed.decode("utf-8"), format="turtle")
        assert storage.upload_file.await_args.args[1] == SPACE_IN_TURTLE
    finally:
        await db.rollback()
        await db.execute(delete(Project).where(Project.owner_id == owner))
        await db.commit()
