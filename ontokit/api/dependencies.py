"""Shared dependencies for API route handlers."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
from uuid import UUID

from fastapi import HTTPException, status
from rdflib import Graph
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ontokit.core.auth import CurrentUser
from ontokit.models.project import Project, get_git_ontology_path

if TYPE_CHECKING:
    from ontokit.git.bare_repository import BareGitRepositoryService
    from ontokit.services.ontology import OntologyService

logger = logging.getLogger(__name__)

# Per-(project, branch) locks to prevent concurrent duplicate graph loads.
_graph_load_locks: dict[tuple[UUID, str], asyncio.Lock] = {}


@asynccontextmanager
async def graph_load_lock(project_id: UUID, branch: str) -> AsyncIterator[None]:
    """Let one request at a time check and load a branch's graph."""
    key = (project_id, branch)
    lock = _graph_load_locks.setdefault(key, asyncio.Lock())
    try:
        async with lock:
            yield
    finally:
        # Remove the lock once no other task holds it, also after a failed load.
        if not lock.locked() and _graph_load_locks.get(key) is lock:
            _graph_load_locks.pop(key, None)


def graph_is_current(
    ontology: "OntologyService", git: "BareGitRepositoryService", project_id: UUID, branch: str
) -> bool:
    """Tell whether the cached graph matches the branch head in git.

    A branch that no longer resolves is never current, so its old graph stops being served.
    """
    if not git.repository_exists(project_id):
        return ontology.is_loaded(project_id, branch)
    head = branch_head(git, project_id, branch)
    return head is not None and ontology.is_loaded(project_id, branch, head)


def branch_head(git: "BareGitRepositoryService", project_id: UUID, branch: str) -> str | None:
    """Return a branch's current commit, or None when it does not resolve."""
    try:
        return git.get_repository(project_id).get_branch_commit_hash(branch)
    except Exception:
        return None


async def load_project_graph(
    project_id: UUID, branch: str | None, db: AsyncSession
) -> tuple[Graph, str]:
    """Load the ontology graph for a project, returning (graph, resolved_branch).

    Resolves the branch to the repository default when not specified,
    loads the ontology from git (falling back to storage), and returns
    the in-memory RDFLib graph.
    """
    from ontokit.git.bare_repository import get_bare_git_service
    from ontokit.services.ontology import get_ontology_service
    from ontokit.services.storage import get_storage_service

    result = await db.execute(
        select(Project)
        .options(selectinload(Project.github_integration))
        .where(Project.id == project_id)
    )
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    if not project.source_file_path:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project does not have an ontology file",
        )

    storage = get_storage_service()
    ontology = get_ontology_service(storage)
    git = get_bare_git_service()

    resolved_branch = await resolve_branch(project_id, branch)

    async with graph_load_lock(project_id, resolved_branch):
        if not graph_is_current(ontology, git, project_id, resolved_branch):
            filename = get_git_ontology_path(project)
            try:
                await ontology.load_from_git(project_id, resolved_branch, filename, git)
            except (FileNotFoundError, KeyError, ValueError):
                if branch is not None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Ontology file not found on branch '{resolved_branch}'",
                    ) from None
                logger.debug(
                    "Git loading failed for project %s branch %s, falling back to storage",
                    project_id,
                    resolved_branch,
                    exc_info=True,
                )
                await ontology.load_from_storage(
                    project_id,
                    project.source_file_path,
                    resolved_branch,
                    branch_head(git, project_id, resolved_branch),
                )

    graph = await ontology.get_graph(project_id, resolved_branch)
    return graph, resolved_branch


async def resolve_branch(project_id: UUID, branch: str | None) -> str:
    """Resolve a branch name, falling back to the repository default."""
    if branch:
        return branch
    from ontokit.git.bare_repository import get_bare_git_service

    git = get_bare_git_service()
    return await asyncio.to_thread(git.get_default_branch, project_id)


async def verify_project_access(
    project_id: UUID, db: AsyncSession, user: CurrentUser | None
) -> None:
    """Verify the user has access to the project.

    For public projects, unauthenticated users are allowed.
    For private projects, the user must be a member.
    """
    from ontokit.services.project_service import get_project_service

    service = get_project_service(db)
    await service.get(project_id, user)
