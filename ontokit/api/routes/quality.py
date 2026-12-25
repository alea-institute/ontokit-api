"""Quality API endpoints — cross-references, consistency checks, duplicate detection."""

import json
import logging
import uuid
from typing import Annotated, Literal
from uuid import UUID

import pydantic
import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from ontokit.api.dependencies import (
    branch_head,
    load_project_graph,
    resolve_branch,
    verify_project_access,
)
from ontokit.api.utils.iri import iri_from_path
from ontokit.api.utils.redis import get_arq_pool
from ontokit.core.auth import OptionalUser, RequiredUser
from ontokit.core.constants import QUALITY_JOB_STATUS_TTL_SECONDS, QUALITY_UPDATES_CHANNEL
from ontokit.core.database import get_db
from ontokit.schemas.quality import (
    ConsistencyCheckResult,
    ConsistencyCheckTriggerResponse,
    CrossReferencesResponse,
    DuplicateDetectionResult,
    DuplicateDetectionTriggerResponse,
    LatestConsistencyCheck,
    LatestDuplicateDetection,
    QualityJobPendingResponse,
)
from ontokit.services.cross_reference_service import get_cross_references

logger = logging.getLogger(__name__)

router = APIRouter()


def _get_redis() -> aioredis.Redis:
    """Get the shared Redis connection pool from the application lifespan."""
    from ontokit.main import redis_pool

    if redis_pool is None:
        raise RuntimeError("Redis pool is not available")
    return redis_pool


def _is_current(project_id: UUID, branch: str, checked_commit: str | None) -> bool | None:
    """Tell whether a branch still points at the commit a check read."""
    from ontokit.git.bare_repository import get_bare_git_service

    git = get_bare_git_service()
    if checked_commit is None or not git.repository_exists(project_id):
        return None
    return branch_head(git, project_id, branch) == checked_commit


def _quality_job_status_response(job_status: bytes | str, job_id: str) -> JSONResponse:
    if job_status in (b"pending", "pending"):
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=QualityJobPendingResponse(job_id=job_id).model_dump(),
        )

    try:
        status_text = job_status.decode("utf-8") if isinstance(job_status, bytes) else job_status
        failure = json.loads(status_text)
    except (ValueError, RecursionError):
        failure = None

    error_message = failure.get("error") if isinstance(failure, dict) else None
    if not isinstance(error_message, str):
        error_message = "Unknown error"
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"Job failed: {error_message}",
    )


def _last_run_key(kind: str, project_id: UUID, branch: str) -> str:
    return f"{kind}_last_run:{project_id}:{branch}"


async def _unfinished_run(
    redis: aioredis.Redis, kind: str, project_id: UUID, branch: str
) -> Literal["running", "failed"] | None:
    """Say how the branch's latest run stands, unless it stored a result or expired.

    Read this before the result. The job stores its result and then deletes its status,
    so a run that finishes between the two reads is never mistaken for no run at all.
    """
    job_id = await redis.get(_last_run_key(kind, project_id, branch))
    if job_id is None:
        return None
    name = job_id.decode("utf-8") if isinstance(job_id, bytes) else job_id
    job_status = await redis.get(f"{kind}_job_status:{project_id}:{name}")
    if job_status is None:
        return None
    return "running" if job_status in (b"pending", "pending") else "failed"


@router.get(
    "/{project_id}/entities/{iri:path}/references",
    response_model=CrossReferencesResponse,
)
async def get_entity_references(
    project_id: UUID,
    iri: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: OptionalUser,
    branch: str | None = Query(default=None, description="Branch name"),
) -> CrossReferencesResponse:
    """Get all cross-references to a specific entity."""
    await verify_project_access(project_id, db, user)
    decoded_iri = iri_from_path(iri)
    graph, _ = await load_project_graph(project_id, branch, db)
    return get_cross_references(graph, decoded_iri)


@router.post(
    "/{project_id}/quality/check",
    response_model=ConsistencyCheckTriggerResponse,
)
async def trigger_consistency_check(
    project_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: RequiredUser,
    branch: str | None = Query(default=None, description="Branch name"),
) -> ConsistencyCheckTriggerResponse:
    """Enqueue a consistency check as a background job."""
    await verify_project_access(project_id, db, user)
    resolved_branch = await resolve_branch(project_id, branch)

    job_id = str(uuid.uuid4())

    # Set pending status before enqueue to avoid race with fast-completing workers
    redis = _get_redis()
    status_key = f"quality_job_status:{project_id}:{job_id}"
    await redis.set(status_key, "pending", ex=QUALITY_JOB_STATUS_TTL_SECONDS)
    await redis.set(
        _last_run_key("quality", project_id, resolved_branch),
        job_id,
        ex=QUALITY_JOB_STATUS_TTL_SECONDS,
    )

    try:
        pool = await get_arq_pool()
        job = await pool.enqueue_job(
            "run_consistency_check_task",
            str(project_id),
            resolved_branch,
            job_id,
        )
        if job is None:
            await redis.delete(status_key)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to enqueue consistency check job",
            )
    except HTTPException:
        raise
    except Exception as e:
        await redis.delete(status_key)
        logger.exception("Failed to enqueue consistency check: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to enqueue consistency check job",
        ) from e

    return ConsistencyCheckTriggerResponse(job_id=job_id)


@router.get(
    "/{project_id}/quality/jobs/{job_id}",
    response_model=ConsistencyCheckResult,
    responses={202: {"model": QualityJobPendingResponse, "description": "Job is still pending"}},
)
async def get_quality_job_result(
    project_id: UUID,
    job_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: OptionalUser,
) -> ConsistencyCheckResult | Response:
    """Get consistency check results by job ID.

    Returns 200 with results when complete, 202 when still pending,
    or 404 when the job ID is unknown or expired.
    """
    await verify_project_access(project_id, db, user)

    redis = _get_redis()
    cached = await redis.get(f"quality_job:{project_id}:{job_id}")
    if cached is not None:
        try:
            return ConsistencyCheckResult.model_validate_json(cached)
        except pydantic.ValidationError as e:
            logger.error("Corrupt cached consistency result for job %s: %s", job_id, e)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Cached result is corrupt",
            ) from e

    # No result yet — check if the job is still pending or failed
    job_status = await redis.get(f"quality_job_status:{project_id}:{job_id}")
    if job_status is not None:
        return _quality_job_status_response(job_status, job_id)

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Job result not found or expired",
    )


@router.get(
    "/{project_id}/quality/issues",
    response_model=LatestConsistencyCheck,
)
async def get_consistency_issues(
    project_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: OptionalUser,
    branch: str | None = Query(default=None, description="Branch name"),
) -> LatestConsistencyCheck:
    """Get the branch's latest consistency check.

    ``checked_at`` is null, with no issues, when no finished check is stored for the branch.
    ``last_run`` tells a branch that was never checked from one whose check is running or failed.
    """
    await verify_project_access(project_id, db, user)

    # Resolve the branch so cache keys match what trigger_consistency_check stored
    resolved_branch = await resolve_branch(project_id, branch)

    redis = _get_redis()
    unfinished = await _unfinished_run(redis, "quality", project_id, resolved_branch)
    cached = await redis.get(f"quality:{project_id}:{resolved_branch}")
    if cached is not None:
        try:
            result = ConsistencyCheckResult.model_validate_json(cached)
            return LatestConsistencyCheck(
                **result.model_dump(),
                is_current=_is_current(project_id, resolved_branch, result.commit_hash),
                last_run=unfinished or "finished",
            )
        except pydantic.ValidationError as e:
            logger.error("Corrupt cached consistency result: %s", e)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Cached result is corrupt",
            ) from e

    # An empty list with a time would read as a clean result.
    return LatestConsistencyCheck(
        project_id=str(project_id),
        branch=resolved_branch,
        issues=[],
        checked_at=None,
        duration_ms=0,
        last_run=unfinished or "none",
    )


@router.post(
    "/{project_id}/quality/duplicates",
    response_model=DuplicateDetectionTriggerResponse,
)
async def detect_duplicates(
    project_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: RequiredUser,
    branch: str | None = Query(default=None, description="Branch name"),
    threshold: float = Query(default=0.85, ge=0.5, le=1.0),
) -> DuplicateDetectionTriggerResponse:
    """Enqueue duplicate detection as a background job."""
    await verify_project_access(project_id, db, user)
    resolved_branch = await resolve_branch(project_id, branch)

    job_id = str(uuid.uuid4())

    # Set pending status before enqueue to avoid race with fast-completing workers
    redis = _get_redis()
    status_key = f"duplicates_job_status:{project_id}:{job_id}"
    await redis.set(status_key, "pending", ex=QUALITY_JOB_STATUS_TTL_SECONDS)
    await redis.set(
        _last_run_key("duplicates", project_id, resolved_branch),
        job_id,
        ex=QUALITY_JOB_STATUS_TTL_SECONDS,
    )

    try:
        pool = await get_arq_pool()
        job = await pool.enqueue_job(
            "run_duplicate_detection_task",
            str(project_id),
            resolved_branch,
            threshold,
            job_id,
        )
        if job is None:
            await redis.delete(status_key)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to enqueue duplicate detection job",
            )
    except HTTPException:
        raise
    except Exception as e:
        await redis.delete(status_key)
        logger.exception("Failed to enqueue duplicate detection: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to enqueue duplicate detection job",
        ) from e

    return DuplicateDetectionTriggerResponse(job_id=job_id)


@router.get(
    "/{project_id}/quality/duplicates/jobs/{job_id}",
    response_model=DuplicateDetectionResult,
    responses={202: {"model": QualityJobPendingResponse, "description": "Job is still pending"}},
)
async def get_duplicate_job_result(
    project_id: UUID,
    job_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: OptionalUser,
) -> DuplicateDetectionResult | Response:
    """Get duplicate detection results by job ID.

    Returns 200 with results when complete, 202 when still pending,
    or 404 when the job ID is unknown or expired.
    """
    await verify_project_access(project_id, db, user)

    redis = _get_redis()
    cached = await redis.get(f"duplicates_job:{project_id}:{job_id}")
    if cached is not None:
        try:
            return DuplicateDetectionResult.model_validate_json(cached)
        except pydantic.ValidationError as e:
            logger.error("Corrupt cached duplicates result for job %s: %s", job_id, e)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Cached result is corrupt",
            ) from e

    # No result yet — check if the job is still pending or failed
    job_status = await redis.get(f"duplicates_job_status:{project_id}:{job_id}")
    if job_status is not None:
        return _quality_job_status_response(job_status, job_id)

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Job result not found or expired",
    )


@router.get(
    "/{project_id}/quality/duplicates/latest",
    response_model=LatestDuplicateDetection,
)
async def get_latest_duplicates(
    project_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: OptionalUser,
    branch: str | None = Query(default=None, description="Branch name"),
) -> LatestDuplicateDetection:
    """Get the branch's latest duplicate detection run.

    ``checked_at`` is null, with no clusters, when no finished run is stored for the branch.
    ``last_run`` tells a branch that was never checked from one whose run is going on or failed.
    """
    await verify_project_access(project_id, db, user)
    resolved_branch = await resolve_branch(project_id, branch)

    redis = _get_redis()
    unfinished = await _unfinished_run(redis, "duplicates", project_id, resolved_branch)
    cached = await redis.get(f"duplicates:{project_id}:{resolved_branch}")
    if cached is not None:
        try:
            result = DuplicateDetectionResult.model_validate_json(cached)
            return LatestDuplicateDetection(
                **result.model_dump(),
                is_current=_is_current(project_id, resolved_branch, result.commit_hash),
                last_run=unfinished or "finished",
            )
        except pydantic.ValidationError as e:
            logger.error("Corrupt cached duplicates result: %s", e)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Cached result is corrupt",
            ) from e

    return LatestDuplicateDetection(
        clusters=[],
        threshold=0.85,
        checked_at=None,
        last_run=unfinished or "none",
    )


@router.websocket("/{project_id}/quality/ws")
async def quality_websocket(
    websocket: WebSocket,
    project_id: UUID,
    token: str | None = Query(default=None, description="Bearer token for authentication"),
) -> None:
    """
    WebSocket endpoint for real-time quality check updates.

    Connect to receive notifications when:
    - Consistency check starts / completes / fails
    - Duplicate detection starts / completes / fails

    Messages are JSON objects with a "type" field indicating the event type.
    Authenticate using the bearer subprotocol or the legacy ``token`` query parameter.
    """
    from ontokit.api.utils.ws_auth import authenticate_ws
    from ontokit.api.utils.ws_forward import forward_project_events, project_reauthorizer

    if not await authenticate_ws(websocket, project_id, token):
        return

    await forward_project_events(
        websocket,
        QUALITY_UPDATES_CHANNEL,
        project_id,
        project_reauthorizer(websocket, project_id),
        pool_factory=get_arq_pool,
    )
