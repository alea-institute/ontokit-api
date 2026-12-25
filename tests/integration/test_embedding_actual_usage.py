"""A paid embedding call counts what the provider billed, not the estimate made before it."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from functools import partial
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ontokit.models.embedding import ProjectEmbeddingConfig
from ontokit.models.llm_config import LLMAuditLog
from ontokit.models.project import Project
from ontokit.services import embedding_service
from ontokit.services.embedding_providers import get_embedding_provider
from ontokit.services.embedding_service import EmbeddingBudgetExceeded, EmbeddingService

PRICE = 0.001
TEXT = "\u79df\u8d41\u5408\u540c"  # four characters, so an estimate of one token


@pytest_asyncio.fixture
async def project_id(
    real_db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[UUID, None]:
    async def pricing(_model: str) -> tuple[float, float]:
        return PRICE, 0.0

    monkeypatch.setattr(embedding_service, "get_model_pricing", pricing)
    monkeypatch.setattr(
        "ontokit.core.database.async_session_maker",
        async_sessionmaker(real_db_session.bind, expire_on_commit=False),
    )
    pid = uuid4()
    real_db_session.add(Project(id=pid, name="Usage", owner_id="owner", is_public=False))
    await real_db_session.flush()
    real_db_session.add(
        ProjectEmbeddingConfig(project_id=pid, monthly_budget_usd=0.01, daily_cap_usd=None)
    )
    await real_db_session.commit()
    yield pid
    await real_db_session.rollback()
    await real_db_session.execute(delete(LLMAuditLog).where(LLMAuditLog.project_id == pid))
    await real_db_session.execute(delete(Project).where(Project.id == pid))
    await real_db_session.commit()


def _answer_with(monkeypatch: pytest.MonkeyPatch, usage: dict[str, Any]) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        count = len(json.loads(request.content)["input"])
        data = [{"index": i, "embedding": [0.0]} for i in range(count)]
        return httpx.Response(200, json={"data": data, **usage})

    client = partial(httpx.AsyncClient, transport=httpx.MockTransport(respond))
    monkeypatch.setattr(httpx, "AsyncClient", client)


async def _embed(db: AsyncSession, project_id: UUID, provider_name: str, texts: list[str]) -> None:
    model = {"openai": "text-embedding-3-small", "voyage": "voyage-3"}[provider_name]
    provider = get_embedding_provider(provider_name, model, "test-key")
    await EmbeddingService(db)._check_and_audit_embedding(
        project_id,
        provider,
        TEXT,
        "embeddings/test",
        "owner",
        partial(provider.embed_batch, texts),
    )


async def _recorded(db: AsyncSession, project_id: UUID) -> list[tuple[int, float]]:
    rows = await db.execute(
        select(LLMAuditLog.input_tokens, LLMAuditLog.cost_estimate_usd).where(
            LLMAuditLog.project_id == project_id
        )
    )
    return [(row.input_tokens, pytest.approx(row.cost_estimate_usd)) for row in rows]


@pytest.mark.parametrize("provider_name", ["openai", "voyage"])
async def test_billed_tokens_replace_the_estimate_and_fill_the_budget(
    real_db_session: AsyncSession,
    project_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
    provider_name: str,
) -> None:
    _answer_with(monkeypatch, {"usage": {"total_tokens": 10}})

    await _embed(real_db_session, project_id, provider_name, [TEXT])

    assert await _recorded(real_db_session, project_id) == [(10, 10 * PRICE)]
    with pytest.raises(EmbeddingBudgetExceeded):
        await _embed(real_db_session, project_id, provider_name, [TEXT])


async def test_requests_of_one_call_add_up(
    real_db_session: AsyncSession, project_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    _answer_with(monkeypatch, {"usage": {"total_tokens": 3}})

    await _embed(real_db_session, project_id, "voyage", [TEXT] * 129)  # Voyage takes 128 a request

    assert await _recorded(real_db_session, project_id) == [(6, 6 * PRICE)]


@pytest.mark.parametrize("usage", [{}, {"usage": None}, {"usage": {"total_tokens": "10"}}])
async def test_estimate_stays_when_the_provider_reports_no_usage(
    real_db_session: AsyncSession,
    project_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
    usage: dict[str, Any],
) -> None:
    _answer_with(monkeypatch, usage)

    await _embed(real_db_session, project_id, "openai", [TEXT])

    assert await _recorded(real_db_session, project_id) == [(1, PRICE)]
