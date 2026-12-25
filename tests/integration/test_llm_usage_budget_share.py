"""The usage dashboard's budget share on real PostgreSQL."""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.api.routes.llm import get_llm_usage
from ontokit.core.auth import CurrentUser
from ontokit.models.llm_config import LLMAuditLog, ProjectLLMConfig
from ontokit.models.project import Project, ProjectMember


@pytest.mark.asyncio
async def test_calls_on_users_own_keys_do_not_consume_the_project_budget(
    real_db_session: AsyncSession,
) -> None:
    db, project_id = real_db_session, uuid4()
    db.add(Project(id=project_id, name="Usage", owner_id="owner"))
    await db.flush()
    db.add_all(
        [
            ProjectMember(project_id=project_id, user_id="owner", role="owner"),
            ProjectLLMConfig(project_id=project_id, provider="openai", monthly_budget_usd=10.0),
            *(
                LLMAuditLog(
                    project_id=project_id,
                    user_id="owner",
                    model="m",
                    provider="openai",
                    endpoint="test",
                    input_tokens=1,
                    output_tokens=1,
                    cost_estimate_usd=cost,
                    is_byo_key=own_key,
                )
                for cost, own_key in ((2.0, False), (30.0, True))
            ),
        ]
    )
    await db.commit()
    try:
        usage = await get_llm_usage(project_id, db, CurrentUser(id="owner"))
    finally:
        await db.execute(delete(Project).where(Project.id == project_id))
        await db.commit()

    assert usage.total_cost_usd == pytest.approx(32.0)  # every call stays visible
    assert usage.budget_consumed_pct == pytest.approx(20.0)  # 2 of 10, not 320 %
