"""Public queue seam for commit-specific ontology index rebuilds."""

from __future__ import annotations

import logging
import uuid

logger = logging.getLogger(__name__)


async def enqueue_ontology_index(*, project_id: uuid.UUID, branch: str, commit_hash: str) -> None:
    """Queue an index rebuild uniquely identified by the exact source commit."""
    from ontokit.api.utils.redis import get_arq_pool

    pool = await get_arq_pool()
    if pool is None:
        return
    await pool.enqueue_job(
        "run_ontology_index_task",
        str(project_id),
        branch,
        commit_hash,
        _job_id=f"ontology-index:{project_id}:{branch}:{commit_hash}",
    )


async def request_ontology_index(project_id: uuid.UUID, branch: str, commit_hash: str) -> None:
    """Queue a rebuild, and carry on without one when the queue is unavailable.

    Readers compare the index with the branch head, so a lost request costs speed only.
    """
    try:
        await enqueue_ontology_index(project_id=project_id, branch=branch, commit_hash=commit_hash)
    except Exception:
        logger.warning("Failed to queue ontology re-index", exc_info=True)


__all__ = ["enqueue_ontology_index", "request_ontology_index"]
