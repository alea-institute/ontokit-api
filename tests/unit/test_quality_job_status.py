"""Direct-handler tests for cached quality job failures."""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.api.routes import quality

PROJECT_ID = UUID("12345678-1234-5678-1234-567812345678")
JOB_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
UNKNOWN_FAILURE_DETAIL = "Job failed: Unknown error"


@pytest.mark.parametrize(
    "get_job_result",
    [
        pytest.param(quality.get_quality_job_result, id="consistency"),
        pytest.param(quality.get_duplicate_job_result, id="duplicates"),
    ],
)
@pytest.mark.parametrize(
    ("job_status", "detail"),
    [
        pytest.param(b"42", UNKNOWN_FAILURE_DETAIL, id="scalar"),
        pytest.param(b'["failure"]', UNKNOWN_FAILURE_DETAIL, id="list"),
        pytest.param(b"\xff", UNKNOWN_FAILURE_DETAIL, id="invalid-utf8"),
        pytest.param(
            b'{"state":"failed","error":42}', UNKNOWN_FAILURE_DETAIL, id="non-string-error"
        ),
        pytest.param(b"not-json", UNKNOWN_FAILURE_DETAIL, id="malformed-json"),
        pytest.param(
            '{"state":"failed","error":"Time limit exceeded"}',
            "Job failed: Time limit exceeded",
            id="valid-failure",
        ),
    ],
)
async def test_cached_job_failure(
    get_job_result: Callable[[UUID, str, AsyncSession, None], Awaitable[object]],
    job_status: bytes | str,
    detail: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = Mock(get=AsyncMock(side_effect=[None, job_status]))
    monkeypatch.setattr(quality, "_get_redis", lambda: redis)
    monkeypatch.setattr(quality, "verify_project_access", AsyncMock())

    with pytest.raises(HTTPException) as exc:
        await get_job_result(PROJECT_ID, JOB_ID, AsyncMock(spec=AsyncSession), None)

    assert exc.value.status_code == 500
    assert exc.value.detail == detail
