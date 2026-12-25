"""Proofs, with real git, that cached graphs leave memory once nobody uses them."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from ontokit import worker
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.services import ontology as ontology_module
from ontokit.services.ontology import OntologyService, get_ontology_service

TURTLE = b"<http://example.test/A> a <http://www.w3.org/2002/07/owl#Class> .\n"


class Clock:
    now = 1_000_000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def repository(tmp_path: Path) -> tuple[BareGitRepositoryService, UUID]:
    git, project_id = BareGitRepositoryService(str(tmp_path)), uuid4()
    git.initialize_repository(project_id, TURTLE, "ontology.ttl")
    for branch in ("suggest/a", "suggest/b"):
        git.create_branch(project_id, branch, "main")
    return git, project_id


@pytest.mark.asyncio
async def test_idle_graph_is_released_and_a_used_one_stays(
    repository: tuple[BareGitRepositoryService, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    git, project_id = repository
    clock = Clock()
    monkeypatch.setattr(ontology_module, "time", clock, raising=False)
    service = OntologyService()
    await service.load_from_git(project_id, "main", "ontology.ttl", git)
    await service.load_from_git(project_id, "suggest/a", "ontology.ttl", git)

    clock.now += 20 * 60
    await service.get_graph(project_id, "main")
    clock.now += 20 * 60
    await service.load_from_git(project_id, "suggest/b", "ontology.ttl", git)

    assert service.is_loaded(project_id, "main")
    assert not service.is_loaded(project_id, "suggest/a")
    assert service.is_loaded(project_id, "suggest/b")


@pytest.mark.asyncio
async def test_worker_keeps_no_graph(
    repository: tuple[BareGitRepositoryService, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    git, project_id = repository
    monkeypatch.setattr(ontology_module, "_ontology_service", None)
    context: dict[str, Any] = {}
    await worker.startup(context)
    try:
        service = get_ontology_service()
        graph = await service.load_from_git(project_id, "main", "ontology.ttl", git)
    finally:
        await worker.shutdown(context)

    assert len(graph) == 1
    assert not service.is_loaded(project_id, "main")
