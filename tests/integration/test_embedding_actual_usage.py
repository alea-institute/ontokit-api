"""A paid embedding call is charged what the provider reports: real PostgreSQL, fake HTTP."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.core import database
from ontokit.models.embedding import ProjectEmbeddingConfig
from ontokit.models.llm_config import LLMAuditLog
from ontokit.models.project import Project
from ontokit.services import embedding_service
from ontokit.services.embedding_providers.openai_provider import OpenAIEmbeddingProvider
from ontokit.services.embedding_providers.voyage_provider import VoyageEmbeddingProvider
from ontokit.services.embedding_service import EmbeddingBudgetExceeded, EmbeddingService

TEXT = "租賃合同" * 10  # 40 characters, so the estimate is 10 tokens
PRICE = 0.01


@pytest_asyncio.fixture
async def project_id(
    real_db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[UUID, None]:
    async def price(_model: str) -> tuple[float, float]:
        return PRICE, 0.0

    monkeypatch.setattr(embedding_service, "get_model_pricing", price)
    monkeypatch.setattr(
        database,
        "async_session_maker",
        async_sessionmaker(real_db_session.bind, expire_on_commit=False),
    )
    pid = uuid4()
    real_db_session.add(Project(id=pid, name="Usage", owner_id="owner"))
    await real_db_session.flush()
    real_db_session.add(ProjectEmbeddingConfig(project_id=pid, daily_cap_usd=0.5))
    await real_db_session.commit()
    yield pid
    await real_db_session.rollback()
    await real_db_session.execute(delete(LLMAuditLog).where(LLMAuditLog.project_id == str(pid)))
    await real_db_session.execute(delete(Project).where(Project.id == pid))
    await real_db_session.commit()


def _answer(monkeypatch: pytest.MonkeyPatch, usage: dict[str, Any]) -> None:
    """Serve every embedding request locally; no request leaves the test."""

    def handler(request: httpx.Request) -> httpx.Response:
        inputs = json.loads(request.content)["input"]
        data = [{"index": i, "embedding": [1.0]} for i in range(len(inputs))]
        return httpx.Response(200, json={"data": data, **usage})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )


async def _embed(db: AsyncSession, project_id: UUID, provider: Any) -> None:
    await EmbeddingService(db)._check_and_audit_embedding(
        project_id, provider, TEXT, "embeddings/test", "user", lambda: provider.embed_text(TEXT)
    )


async def _charges(db: AsyncSession, project_id: UUID) -> list[tuple[int, float]]:
    rows = await db.execute(
        select(LLMAuditLog.input_tokens, LLMAuditLog.cost_estimate_usd).where(
            LLMAuditLog.project_id == str(project_id)
        )
    )
    return [(row.input_tokens, round(row.cost_estimate_usd, 6)) for row in rows]


@pytest.mark.parametrize("provider_class", [OpenAIEmbeddingProvider, VoyageEmbeddingProvider])
async def test_reported_usage_replaces_the_estimate_and_counts_against_the_cap(
    real_db_session: AsyncSession,
    project_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
    provider_class: Any,
) -> None:
    _answer(monkeypatch, {"usage": {"total_tokens": 45}})
    provider = provider_class(api_key="synthetic")

    await _embed(real_db_session, project_id, provider)

    assert await _charges(real_db_session, project_id) == [(45, 0.45)]
    # $0.45 of the $0.50 cap is gone, so a second call estimated at $0.10 must be refused.
    with pytest.raises(EmbeddingBudgetExceeded):
        await _embed(real_db_session, project_id, provider)


@pytest.mark.parametrize("usage", [{}, {"usage": None}, {"usage": {"total_tokens": "45"}}])
async def test_missing_usage_keeps_the_estimate(
    real_db_session: AsyncSession,
    project_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
    usage: dict[str, Any],
) -> None:
    _answer(monkeypatch, usage)

    await _embed(real_db_session, project_id, OpenAIEmbeddingProvider(api_key="synthetic"))

    assert await _charges(real_db_session, project_id) == [(10, 0.1)]
