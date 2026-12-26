"""One project's failed sync cannot stop the GitHub sweep for the projects after it."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.project import Project
from ontokit.models.pull_request import GitHubIntegration
from ontokit.worker import sync_github_projects


@pytest_asyncio.fixture
async def project_ids(real_db_session: AsyncSession) -> AsyncGenerator[list[UUID], None]:
    db = real_db_session
    # Other tests' leftovers must not take part in the sweep.
    await db.execute(update(GitHubIntegration).values(sync_enabled=False))
    ids = [uuid4() for _ in range(4)]
    for pid in ids:
        db.add(Project(id=pid, name="Sweep", owner_id="owner"))
        await db.flush()
        db.add(GitHubIntegration(project_id=pid, repo_owner="example", repo_name=f"r-{pid}"))
    await db.commit()
    yield ids
    await db.rollback()
    await db.execute(delete(Project).where(Project.id.in_(ids)))
    await db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["sync", "database", "landed-suggestions"])
async def test_a_failed_sync_spares_the_rest(
    real_db_session: AsyncSession,
    project_ids: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
    failing: str,
) -> None:
    db = real_db_session
    synced: list[UUID] = []

    async def sync(integration: GitHubIntegration, *_args: object) -> dict[str, str]:
        assert integration.project.name == "Sweep"
        synced.append(integration.project_id)
        if len(synced) == 1 and failing == "sync":
            raise OSError("network is down")
        if len(synced) == 1 and failing == "database":
            await db.execute(text("SELECT 1/0"))
        integration.sync_status = "synced"
        await db.commit()
        return {"status": "ok"}

    async def finish(_self: object, *_args: object) -> None:
        if len(synced) == 1 and failing == "landed-suggestions":
            raise RuntimeError("finish")

    monkeypatch.setattr("ontokit.worker.sync_github_project", sync)
    monkeypatch.setattr(
        "ontokit.services.mirror_credential.resolve_mirror_credential",
        AsyncMock(return_value="token"),
    )
    monkeypatch.setattr(
        "ontokit.services.suggestion_service.SuggestionService.finish_landed_suggestions", finish
    )

    async with AsyncSession(db.bind, expire_on_commit=False) as session:
        # The task's own session, as the worker makes it.
        db = session
        result = await sync_github_projects({"db": session})

    errors = 0 if failing == "landed-suggestions" else 1
    assert result == {"total": 4, "synced": 4 - errors, "errors": errors}
    assert sorted(synced) == sorted(project_ids)
    rows = await real_db_session.scalars(
        select(GitHubIntegration.sync_status).where(GitHubIntegration.project_id.in_(project_ids))
    )
    assert list(rows).count("synced") == 4 - errors


@pytest.mark.asyncio
async def test_a_project_disconnected_during_the_sweep_is_skipped(
    real_db_session: AsyncSession, project_ids: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    synced: list[UUID] = []

    async def sync(integration: GitHubIntegration, *_args: object) -> dict[str, str]:
        synced.append(integration.project_id)
        if len(synced) == 1:
            await real_db_session.execute(
                delete(GitHubIntegration).where(
                    GitHubIntegration.project_id.in_(set(project_ids) - set(synced))
                )
            )
            await real_db_session.commit()
            raise OSError("network is down")
        return {"status": "ok"}

    monkeypatch.setattr("ontokit.worker.sync_github_project", sync)
    monkeypatch.setattr(
        "ontokit.services.mirror_credential.resolve_mirror_credential",
        AsyncMock(return_value="token"),
    )

    async with AsyncSession(real_db_session.bind, expire_on_commit=False) as session:
        result = await sync_github_projects({"db": session})

    assert result == {"total": 4, "synced": 0, "errors": 1}
    assert len(synced) == 1
