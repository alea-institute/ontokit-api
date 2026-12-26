"""AI context, translation coverage, and duplicate detection follow the branch, not an old index.

Real PostgreSQL and git throughout; only the language model and the job queue are stand-ins.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from arq import Retry
from fastapi import FastAPI
from rdflib import Graph
from rdflib.namespace import RDFS
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit import worker
from ontokit.api.routes import generation, translation
from ontokit.core.auth import CurrentUser, get_current_user, get_current_user_optional
from ontokit.core.config import settings
from ontokit.core.database import get_db
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.llm_config import ProjectLLMConfig
from ontokit.models.llm_generated_entity import LLMGeneratedEntity
from ontokit.models.ontology_index import OntologyIndexStatus
from ontokit.models.project import Project, ProjectMember
from ontokit.models.translation import ProjectTranslationConfig
from ontokit.services.ontology import OntologyService
from ontokit.services.ontology_index import OntologyIndexService

OWNER = CurrentUser(id="owner", name="Owner")
NS = "http://example.test/o#"
BEFORE = f"""@prefix : <{NS}> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
:Root a owl:Class ; rdfs:label "Root"@en .
:Old a owl:Class ; rdfs:label "Lease agreement"@en ; rdfs:subClassOf :Root .
"""
# The old class is gone, and two new ones share a label.
AFTER = f"""@prefix : <{NS}> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
:Root a owl:Class ; rdfs:label "Root"@en .
:New a owl:Class ; rdfs:label "Payment duty"@en ; rdfs:subClassOf :Root .
:Twin a owl:Class ; rdfs:label "Payment duty"@en ; rdfs:subClassOf :Root .
"""


class Case:
    def __init__(self, db: AsyncSession, root: Path, client: httpx.AsyncClient) -> None:
        self.db, self.client = db, client
        self.git = BareGitRepositoryService(str(root))
        self.project_id: UUID = uuid4()
        self.pool = AsyncMock()

    def head(self) -> str:
        return self.git.get_repository(self.project_id).get_branch_commit_hash("main")

    def commit(self, content: str) -> None:
        """Move the branch without queueing a rebuild, as a remote sync does."""
        self.git.commit_changes(
            self.project_id, content.encode(), "ontology.ttl", "Change", branch_name="main"
        )

    async def index(self, content: str) -> None:
        await OntologyIndexService(self.db).full_reindex(
            self.project_id, "main", Graph().parse(data=content, format="turtle"), self.head()
        )

    async def get(self, path: str, **params: str) -> Any:
        response = await self.client.get(
            f"/projects/{self.project_id}/{path}", params={"branch": "main", **params}
        )
        assert response.status_code == 200, response.text
        return response.json()

    async def post(self, path: str, body: dict[str, Any]) -> Any:
        response = await self.client.post(f"/projects/{self.project_id}/{path}", json=body)
        assert response.status_code == 200, response.text
        return response.json()

    async def detect(self, job_try: int = 1) -> dict[str, Any]:
        """Run the worker's job and return the result it stored."""
        redis = AsyncMock()
        await worker.run_duplicate_detection_task(
            {"db": self.db, "redis": redis, "job_try": job_try}, str(self.project_id), "main"
        )
        return json.loads(redis.set.await_args_list[-1].args[1])  # type: ignore[no-any-return]


@pytest_asyncio.fixture
async def case(
    real_db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Case]:
    db = real_db_session
    monkeypatch.setattr(settings, "git_repos_base_path", str(tmp_path))
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)

    async def request_db() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session

    app = FastAPI()
    app.include_router(generation.router)
    app.include_router(translation.router, prefix="/projects")
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_current_user] = lambda: OWNER
    app.dependency_overrides[get_current_user_optional] = lambda: OWNER
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        result = Case(db, tmp_path, client)
        app.dependency_overrides[translation._get_git] = lambda: result.git
        result.git.initialize_repository(result.project_id, BEFORE.encode(), "ontology.ttl")
        project = Project(
            id=result.project_id,
            name="Readers",
            owner_id=OWNER.id,
            source_file_path=f"projects/{result.project_id}/ontology.ttl",
        )
        project.members.append(ProjectMember(user_id=OWNER.id, role="owner"))
        db.add(project)
        await db.flush()
        db.add(ProjectLLMConfig(project_id=result.project_id, provider="ollama", model="synthetic"))
        db.add(ProjectTranslationConfig(project_id=result.project_id, language_tags=["es"]))
        await db.commit()
        await result.index(BEFORE)

        ontology = OntologyService()
        monkeypatch.setattr("ontokit.services.ontology._ontology_service", ontology)
        for user in ("ontokit.git.bare_repository", "ontokit.api.routes.generation"):
            monkeypatch.setattr(f"{user}.get_bare_git_service", lambda: result.git, raising=False)
        monkeypatch.setattr("ontokit.services.storage.get_storage_service", MagicMock())
        monkeypatch.setattr("ontokit.worker.get_storage_service", MagicMock())
        monkeypatch.setattr(
            "ontokit.api.utils.redis.get_arq_pool", AsyncMock(return_value=result.pool)
        )
        monkeypatch.setattr(generation, "_get_redis", lambda: None)
        # Spending and provenance records use sessions of their own.
        monkeypatch.setattr(generation, "async_session_maker", sessions)
        monkeypatch.setattr(generation, "_ledger_engine", db.bind)
        monkeypatch.setattr("ontokit.core.database.async_session_maker", sessions)
        yield result
    await db.rollback()
    await OntologyIndexService(db).delete_project_index(result.project_id)
    await db.execute(delete(Project).where(Project.id == result.project_id))
    await db.commit()


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """A language model that proposes one class and records its prompt."""
    provider = AsyncMock()
    provider.chat.return_value = (json.dumps([{"label": "Payment duty"}]), 1, 1)
    monkeypatch.setattr(generation, "get_provider", lambda **_: provider)
    return provider


@pytest.mark.asyncio
async def test_ai_context_shows_the_branch_head(case: Case, model: AsyncMock) -> None:
    case.commit(AFTER)

    answer = await case.post(
        "llm/generate-suggestions",
        {"class_iri": f"{NS}Root", "branch": "main", "suggestion_type": "children"},
    )

    prompt = json.dumps(model.chat.await_args.args[0])
    assert "Payment duty" in prompt
    assert "Lease agreement" not in prompt
    # The proposal repeats a class that only the branch holds.
    assert [s["duplicate_verdict"] for s in answer["suggestions"]] == ["block"]


@pytest.mark.asyncio
async def test_ai_context_finds_a_class_that_is_not_indexed_yet(
    case: Case, model: AsyncMock
) -> None:
    case.commit(AFTER)

    await case.post(
        "llm/generate-suggestions",
        {"class_iri": f"{NS}New", "branch": "main", "suggestion_type": "siblings"},
    )

    assert "Root" in json.dumps(model.chat.await_args.args[0])


@pytest.mark.asyncio
async def test_validation_sees_a_cycle_that_the_branch_would_close(case: Case) -> None:
    case.commit(AFTER)

    answer = await case.post(
        "llm/validate-entity",
        {
            "entity_iri": f"{NS}Root",
            "label": "Root",
            "parent_iris": [f"{NS}New"],
            "labels": [{"value": "Root", "lang": "en"}],
        },
    )

    assert "VALID-03" in [error["code"] for error in answer["errors"]]


PARENTS = [f"P{number}" for number in range(6)]
MANY_PARENTS = (
    BEFORE
    + "".join(f":{name} a owl:Class .\n" for name in PARENTS)
    + f":Shared a owl:Class ; rdfs:subClassOf {', '.join(f':{name}' for name in PARENTS)} .\n"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("indexed", [True, False], ids=["index", "graph"])
async def test_validation_follows_every_parent(case: Case, indexed: bool) -> None:
    """Whichever parent a cycle runs through, the proposal is refused."""
    case.commit(MANY_PARENTS)
    if indexed:
        await case.index(MANY_PARENTS)

    async def codes(entity: str, parent: str) -> list[str]:
        answer = await case.post(
            "llm/validate-entity",
            {
                "entity_iri": f"{NS}{entity}",
                "label": entity,
                "parent_iris": [f"{NS}{parent}"],
                "labels": [{"value": entity, "lang": "en"}],
            },
        )
        return [error["code"] for error in answer["errors"]]

    assert {name: await codes(name, "Shared") for name in PARENTS} == {
        name: ["VALID-03"] for name in PARENTS
    }
    assert await codes("Shared", "Shared") == ["VALID-03"]
    assert await codes("Shared", "Root") == []


@pytest.mark.asyncio
async def test_without_a_branch_both_read_the_default_one(case: Case, model: AsyncMock) -> None:
    """An imported repository may call its default branch anything."""
    case.commit(AFTER)
    repo = case.git.get_repository(case.project_id).repo
    repo.references["refs/heads/main"].rename("refs/heads/trunk")
    repo.set_head("refs/heads/trunk")

    answer = await case.post(
        "llm/validate-entity",
        {
            "entity_iri": f"{NS}Root",
            "label": "Root",
            "parent_iris": [f"{NS}New"],
            "labels": [{"value": "Root", "lang": "en"}],
        },
    )
    await case.post(
        "llm/generate-suggestions", {"class_iri": f"{NS}Root", "suggestion_type": "children"}
    )

    assert "VALID-03" in [error["code"] for error in answer["errors"]]
    assert "Payment duty" in json.dumps(model.chat.await_args.args[0])
    branch = await case.db.scalar(
        select(LLMGeneratedEntity.branch).where(LLMGeneratedEntity.project_id == case.project_id)
    )
    assert branch == "trunk"


@pytest.mark.asyncio
async def test_translation_coverage_counts_the_branch_head(case: Case) -> None:
    assert (await case.get("translation/coverage"))["total_entities"] == 2
    case.pool.enqueue_job.assert_not_awaited()

    case.commit(AFTER)

    assert (await case.get("translation/coverage"))["total_entities"] == 3
    state = await case.get("translation/entity-state", entity_iri=f"{NS}New")
    assert [(item["predicate"], item["state"]) for item in state["items"]] == [
        (str(RDFS.label), "missing")
    ]
    gone = await case.get("translation/entity-state", entity_iri=f"{NS}Old")
    assert gone["items"] == []
    # Each read asks for the same rebuild, and the queue keeps one per job ID.
    jobs = {call.kwargs["_job_id"] for call in case.pool.enqueue_job.await_args_list}
    assert jobs == {f"ontology-index:{case.project_id}:main:{case.head()}"}


@pytest.mark.asyncio
async def test_coverage_of_a_missing_branch_stays_empty(case: Case) -> None:
    assert (await case.get("translation/coverage", branch="gone"))["total_entities"] == 0


@pytest.mark.asyncio
async def test_duplicate_detection_updates_an_old_index_first(case: Case) -> None:
    case.commit(AFTER)

    result = await case.detect()

    assert result["commit_hash"] == case.head()
    [cluster] = result["clusters"]
    assert {entity["iri"] for entity in cluster["entities"]} == {f"{NS}New", f"{NS}Twin"}


@pytest.mark.asyncio
async def test_duplicate_detection_waits_for_a_run_that_holds_the_index(case: Case) -> None:
    case.commit(AFTER)
    await case.db.execute(
        update(OntologyIndexStatus)
        .where(OntologyIndexStatus.project_id == case.project_id)
        .values(status="indexing", updated_at=datetime.now(UTC))
    )
    await case.db.commit()

    with pytest.raises(Retry):
        await case.detect()
    with pytest.raises(ValueError, match="still being updated"):
        await case.detect(job_try=worker.ONTOLOGY_INDEX_MAX_TRIES)
