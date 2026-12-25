"""Proofs that a push the remote refuses is never reported as a success."""

from __future__ import annotations

import socket
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.project import Project
from ontokit.models.pull_request import GitHubIntegration
from ontokit.services.github_sync import sync_github_project

REFUSE = "#!/bin/sh\necho 'protected branch' >&2\nexit 1\n"


@pytest.fixture
def remote(tmp_path: Path) -> Iterator[tuple[Path, str]]:
    """Serve one bare repository with git's own server, which runs its hooks."""
    path = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(path)], check=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = subprocess.Popen(
        [
            "git",
            "daemon",
            "--export-all",
            "--enable=receive-pack",
            "--listen=127.0.0.1",
            f"--port={port}",
            f"--base-path={tmp_path}",
        ],
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                assert server.poll() is None and time.monotonic() < deadline, "no git server"
                time.sleep(0.05)
        yield path, f"git://127.0.0.1:{port}/remote.git"
    finally:
        server.terminate()
        server.wait(timeout=10)


@pytest_asyncio.fixture
async def project_id(real_db_session: AsyncSession) -> AsyncIterator[UUID]:
    result = uuid4()
    real_db_session.add(Project(id=result, name="Push rejection", owner_id="owner"))
    await real_db_session.commit()
    try:
        yield result
    finally:
        await real_db_session.rollback()
        await real_db_session.execute(delete(Project).where(Project.id == result))
        await real_db_session.commit()


def _refs(path: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(path), "for-each-ref", "--format=%(refname)"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.mark.parametrize("refused", [True, False])
def test_push_reports_what_the_remote_did(
    tmp_path: Path, remote: tuple[Path, str], refused: bool
) -> None:
    path, url = remote
    if refused:
        hook = path / "hooks" / "update"
        hook.write_text(REFUSE)
        hook.chmod(0o755)
    service = BareGitRepositoryService(str(tmp_path / "repos"))
    project = uuid4()
    service.initialize_repository(project, b"# ontology\n", "ontology.ttl")
    repo = service.get_repository(project)
    repo.add_remote("origin", url)

    assert repo.push(branch="main") is not refused
    assert _refs(path) == ("" if refused else "refs/heads/main")


@pytest.mark.asyncio
async def test_refused_push_shows_as_a_sync_error(
    tmp_path: Path,
    remote: tuple[Path, str],
    real_db_session: AsyncSession,
    project_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, url = remote
    hook = path / "hooks" / "update"
    hook.write_text(REFUSE)
    hook.chmod(0o755)
    integration = GitHubIntegration(
        project_id=project_id, repo_owner="org", repo_name="repo", sync_enabled=True
    )
    real_db_session.add(integration)
    await real_db_session.commit()
    monkeypatch.setattr(
        "ontokit.services.github_sync.authorize_integration_target",
        AsyncMock(return_value=AsyncMock(token=None, capability=None)),
    )
    service = BareGitRepositoryService(str(tmp_path / "repos"))
    service.initialize_repository(project_id, b"# ontology\n", "ontology.ttl")
    service.get_repository(project_id).add_remote("origin", url)

    result = await sync_github_project(integration, "synthetic", service, real_db_session)

    assert result == {"status": "error", "reason": "push_failed"}
    await real_db_session.refresh(integration)
    assert (integration.sync_status, integration.last_sync_at) == ("error", None)
