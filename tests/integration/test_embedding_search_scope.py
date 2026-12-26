"""Vector searches find a project's own matches among other projects' vectors."""

from __future__ import annotations

import math
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.embedding import EntityEmbedding
from ontokit.models.project import Project
from ontokit.services.embedding_service import EmbeddingService

from .conftest import needs_db

pytestmark = needs_db

DIMENSIONS = 384


def _vector(first: float, second: float, position: int) -> list[float]:
    """A vector near the first two axes, made distinct by a small third component."""
    return [first, second, position / 10_000] + [0.0] * (DIMENSIONS - 3)


@pytest_asyncio.fixture
async def small_project(real_db_session: AsyncSession) -> UUID:
    """A project whose vectors lie farther from the query than another project's 1,000."""
    small, big = uuid4(), uuid4()
    for project_id in (small, big):
        real_db_session.add(
            Project(id=project_id, name="Search", owner_id="owner", is_public=False)
        )
    await real_db_session.flush()
    rows = [(big, _vector(1.0, 0.0, n), n) for n in range(1000)]
    rows += [(small, _vector(1.0, 0.8, n), n) for n in range(1000)]
    await real_db_session.execute(
        insert(EntityEmbedding),
        [
            {
                "project_id": project_id,
                "branch": "main",
                "entity_iri": f"http://example.org/{n}",
                "entity_type": "class",
                "label": str(n),
                "embedding_text": str(n),
                "embedding": vector,
                "dimensions": DIMENSIONS,
                "provider": "local",
                "model_name": "all-MiniLM-L6-v2",
                "deprecated": False,
            }
            for project_id, vector, n in rows
        ],
    )
    await real_db_session.execute(text("ANALYZE entity_embeddings"))
    return small


@pytest.fixture
def service(real_db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> EmbeddingService:
    provider = MagicMock(provider_name="local", dimensions=DIMENSIONS)
    provider.embed_text = AsyncMock(return_value=_vector(1.0, 0.0, 0))
    monkeypatch.setattr(EmbeddingService, "_get_provider", AsyncMock(return_value=provider))
    return EmbeddingService(real_db_session)


async def test_semantic_search(service: EmbeddingService, small_project: UUID) -> None:
    response = await service.semantic_search(small_project, "main", "lease", limit=20)

    assert len(response.results) == 20
    scores = [result.score for result in response.results]
    assert scores == sorted(scores, reverse=True)


async def test_search_across_branches(service: EmbeddingService, small_project: UUID) -> None:
    results = await service.semantic_search_all_branches(small_project, "lease", limit=20)

    assert len(results) == 20


async def test_similar_entities(
    service: EmbeddingService, small_project: UUID, real_db_session: AsyncSession
) -> None:
    # Moved next to the other project's vectors, its neighbours at home are farther away.
    await real_db_session.execute(
        text(
            "UPDATE entity_embeddings SET embedding = CAST(:vector AS vector)"
            " WHERE project_id = :project_id AND entity_iri = 'http://example.org/0'"
        ),
        {"vector": str(_vector(1.0, 0.0, 0)), "project_id": small_project},
    )

    similar = await service.find_similar(small_project, "main", "http://example.org/0", limit=10)

    assert len(similar) == 10


async def test_all_zero_vectors_do_not_hide_the_matches(
    service: EmbeddingService, small_project: UUID, real_db_session: AsyncSession
) -> None:
    # Cosine distance to an all-zero vector is NaN, which PostgreSQL sorts above any number.
    await real_db_session.execute(
        text(
            "UPDATE entity_embeddings SET embedding = CAST(:vector AS vector)"
            " WHERE project_id = :project_id AND CAST(label AS integer) >= 900"
        ),
        {"vector": str([0.0] * DIMENSIONS), "project_id": small_project},
    )

    response = await service.semantic_search(small_project, "main", "lease", limit=20)
    across = await service.semantic_search_all_branches(small_project, "lease", limit=20)
    similar = await service.find_similar(small_project, "main", "http://example.org/0", limit=10)

    assert len(response.results) == 20
    assert len(similar) == 10
    assert len(across) == 20
    assert all(math.isfinite(result.score) for result in across)
