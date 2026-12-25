"""One project's database error cannot fail the rest of the normalization sweep."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.models.project import Project
from ontokit.services.normalization_service import NormalizationService
from ontokit.worker import check_all_projects_normalization

# rdf:type is never written out by the canonical form, so this always needs normalizing.
SOURCE = b"""@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
<http://example.org/Contract> rdf:type owl:Class .
"""


@pytest_asyncio.fixture
async def project_ids(real_db_session: AsyncSession) -> AsyncGenerator[list[UUID], None]:
    ids = [uuid4() for _ in range(3)]
    for pid in ids:
        real_db_session.add(
            Project(id=pid, name="Sweep", owner_id="owner", source_file_path="b/o.ttl")
        )
    await real_db_session.commit()
    yield ids
    await real_db_session.rollback()
    await real_db_session.execute(delete(Project).where(Project.id.in_(ids)))
    await real_db_session.commit()


@pytest.mark.parametrize("swallowed", [False, True], ids=["raised", "swallowed"])
async def test_database_error_in_one_project_spares_the_rest(
    real_db_session: AsyncSession,
    project_ids: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
    swallowed: bool,
) -> None:
    checked: list[UUID] = []
    real_check = NormalizationService.check_normalization_status

    async def check(self: NormalizationService, project: Project) -> dict[str, Any]:
        checked.append(project.id)
        if len(checked) == 1:
            try:
                await self.db.execute(text("SELECT 1/0"))
            except Exception as e:
                # The real check reports an error it meets while reading the file.
                if not swallowed:
                    raise
                return {"needs_normalization": False, "last_run": None, "error": str(e)}
        return await real_check(self, project)

    monkeypatch.setattr(NormalizationService, "check_normalization_status", check)
    storage = Mock(bucket="b", download_file=AsyncMock(return_value=SOURCE))
    git = Mock()
    git.repository_exists.return_value = False
    with (
        patch("ontokit.worker.get_storage_service", return_value=storage),
        patch("ontokit.services.normalization_service.get_git_service", return_value=git),
    ):
        result = await check_all_projects_normalization(
            {"db": real_db_session, "redis": AsyncMock()}
        )

    # Other tests may leave projects behind, so look only at this test's own.
    failed = checked[0]
    expected = {str(pid) for pid in project_ids if pid != failed}
    assert expected <= set(result["project_ids"])
