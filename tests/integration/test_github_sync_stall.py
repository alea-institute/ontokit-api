"""A slow or silent GitHub connection holds one sync, never the whole worker."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pygit2
import pytest

from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.pull_request import GitHubIntegration
from ontokit.services.github_sync import sync_github_project


@pytest.fixture
def silent_server() -> Iterator[str]:
    """Accept connections and never answer, until the test ends."""
    listener = socket.create_server(("127.0.0.1", 0))
    connections: list[socket.socket] = []

    def accept() -> None:
        while True:
            try:
                connections.append(listener.accept()[0])
            except OSError:
                return

    threading.Thread(target=accept, daemon=True).start()
    yield f"http://127.0.0.1:{listener.getsockname()[1]}/repo.git"
    listener.close()
    for connection in connections:
        connection.close()


@pytest.fixture
def short_timeout() -> Iterator[None]:
    before = pygit2.settings.server_timeout
    pygit2.settings.server_timeout = 1_000
    yield
    pygit2.settings.server_timeout = before


def test_git_gives_up_on_a_silent_server() -> None:
    assert 0 < pygit2.settings.server_connect_timeout <= 60_000
    assert 0 < pygit2.settings.server_timeout <= 300_000


@pytest.mark.asyncio
@pytest.mark.usefixtures("short_timeout")
async def test_other_jobs_run_while_a_sync_waits(
    tmp_path: Path, silent_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "ontokit.services.github_sync.authorize_integration_target",
        AsyncMock(return_value=AsyncMock(token=None)),
    )
    git = BareGitRepositoryService(str(tmp_path))
    integration = GitHubIntegration(project_id=uuid4(), default_branch="main")
    git.get_repository(integration.project_id).repo.remotes.create("origin", silent_server)

    longest_pause = 0.0

    async def another_job() -> None:
        nonlocal longest_pause
        while True:
            before = time.monotonic()
            await asyncio.sleep(0.01)
            longest_pause = max(longest_pause, time.monotonic() - before)

    job = asyncio.create_task(another_job())
    await asyncio.sleep(0)
    started = time.monotonic()
    result = await sync_github_project(integration, "token", git, AsyncMock())
    waited = time.monotonic() - started
    await asyncio.sleep(0.02)
    job.cancel()

    assert result == {"status": "error", "reason": "fetch_failed"}
    assert integration.sync_status == "error"
    assert waited >= 0.9
    assert longest_pause < 0.5
