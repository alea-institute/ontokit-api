"""A quality job that runs out of time says so, and takes its process with it."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest

from ontokit.api.routes import quality as routes
from ontokit.core.auth import CurrentUser
from ontokit.worker import (
    WorkerSettings,
    run_consistency_check_task,
    run_duplicate_detection_task,
)

RUN_SECONDS = 6


def _slow_check(content: str, *_args: Any) -> None:
    """Runs in the check's own process: reports its pid, then works past the timeout."""
    Path(content).write_text(str(os.getpid()))
    time.sleep(RUN_SECONDS)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _db() -> AsyncMock:
    project = Mock(
        source_file_path="o.ttl",
        git_ontology_path=None,
        github_integration=None,
        git_file_path=None,
    )
    return AsyncMock(
        execute=AsyncMock(return_value=Mock(scalar_one_or_none=Mock(return_value=project)))
    )


@pytest.mark.asyncio
async def test_timed_out_check_reports_failure_and_frees_the_worker(
    real_redis: Any, tmp_path: Path
) -> None:
    project_id, job_id = str(uuid4()), str(uuid4())
    status_key = f"quality_job_status:{project_id}:{job_id}"
    await real_redis.set(status_key, "pending", ex=60)
    pid_file = tmp_path / "pid"
    git = Mock()
    git.return_value.repository_exists.return_value = True
    git.return_value.get_file_from_branch.return_value = str(pid_file).encode()

    longest_pause = 0.0

    async def other_job() -> None:
        nonlocal longest_pause
        while True:
            before = time.monotonic()
            await asyncio.sleep(0.05)
            longest_pause = max(longest_pause, time.monotonic() - before)

    heartbeat = asyncio.create_task(other_job())
    try:
        with (
            patch("ontokit.worker.BareGitRepositoryService", git),
            patch("ontokit.worker._parse_and_run_consistency_check", _slow_check),
            pytest.raises(TimeoutError),
        ):
            # ARQ runs a job exactly this way: wait_for around the coroutine.
            await asyncio.wait_for(
                run_consistency_check_task(
                    {"db": _db(), "redis": real_redis}, project_id, "main", job_id
                ),
                2,
            )
        await asyncio.sleep(0.1)
        failure = json.loads(await real_redis.get(status_key))
    finally:
        heartbeat.cancel()
        await real_redis.delete(status_key)

    assert failure["state"] == "failed"
    assert "longer than 900 seconds" in failure["error"]
    assert not _alive(int(pid_file.read_text()))
    assert longest_pause < RUN_SECONDS / 3, "the event loop waited for the process"


@pytest.mark.asyncio
async def test_timed_out_duplicate_detection_reports_failure(real_redis: Any) -> None:
    project_id, job_id = str(uuid4()), str(uuid4())
    status_key = f"duplicates_job_status:{project_id}:{job_id}"
    await real_redis.set(status_key, "pending", ex=60)

    async def slow(*_args: Any) -> None:
        await asyncio.sleep(30)

    try:
        with (
            patch("ontokit.services.duplicate_detection_service.find_duplicates_sql", slow),
            pytest.raises(TimeoutError),
        ):
            await asyncio.wait_for(
                run_duplicate_detection_task(
                    {"db": _db(), "redis": real_redis}, project_id, "main", 0.85, job_id
                ),
                0.5,
            )
        failure = json.loads(await real_redis.get(status_key))
    finally:
        await real_redis.delete(status_key)

    assert failure["state"] == "failed"
    assert "longer than 900 seconds" in failure["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("trigger", "task", "prefix"),
    [
        ("trigger_consistency_check", "run_consistency_check_task", "quality_job_status"),
        ("detect_duplicates", "run_duplicate_detection_task", "duplicates_job_status"),
    ],
)
async def test_pending_status_outlives_the_longest_run(
    real_redis: Any, trigger: str, task: str, prefix: str
) -> None:
    """A status that expires mid-run makes a working job read as unknown (404)."""
    project_id = uuid4()
    with (
        patch.object(routes, "verify_project_access", AsyncMock()),
        patch.object(routes, "resolve_branch", AsyncMock(return_value="main")),
        patch.object(routes, "_get_redis", return_value=real_redis),
        patch.object(routes, "get_arq_pool", AsyncMock(return_value=AsyncMock())),
    ):
        response = await getattr(routes, trigger)(
            project_id, db=AsyncMock(), user=CurrentUser(id="owner"), branch=None
        )
    key = f"{prefix}:{project_id}:{response.job_id}"
    ttl = await real_redis.ttl(key)
    await real_redis.delete(key)

    [timeout] = [
        entry.timeout_s
        for entry in WorkerSettings.functions
        if getattr(entry, "name", None) == task  # registered with func(...)
    ]
    assert ttl > timeout
