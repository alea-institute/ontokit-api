"""GitHub sync service for periodic pull/push of GitHub-connected projects."""

import asyncio
import logging
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID
from weakref import WeakValueDictionary

import pygit2
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.core.config import settings
from ontokit.git.bare_repository import BareGitRepositoryService
from ontokit.models.pull_request import GitHubIntegration
from ontokit.services.branch_lock import branch_write_lock
from ontokit.services.change_history_reconciler import enqueue_change_history
from ontokit.services.demo_target_authorizer import (
    DemoTargetDenied,
    authorize_integration_target,
)

logger = logging.getLogger(__name__)

# arq task that syncs one project after a default-branch push webhook.
GITHUB_PROJECT_SYNC_TASK = "sync_github_project_task"


class _Turn:
    """Lets one sync at a time work on a project, and runs its network calls in threads."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._transfer: asyncio.Future[bool] | None = None

    async def __aenter__(self) -> None:
        await self._lock.acquire()
        try:
            if self._transfer is not None:
                # The sync before this one was cancelled, for example at the worker's job
                # limit. That ends its wait, but not the thread that moves its data.
                await asyncio.wait([self._transfer])
        except BaseException:
            self._lock.release()
            raise

    async def __aexit__(self, *_exc: object) -> None:
        self._lock.release()

    async def run(self, call: Callable[..., bool], **options: Any) -> bool:
        """Run one blocking git call in a thread, and remember it until it ends."""
        self._transfer = asyncio.ensure_future(asyncio.to_thread(call, **options))
        self._transfer.add_done_callback(self._ended)
        return await asyncio.shield(self._transfer)

    def _ended(self, transfer: "asyncio.Future[bool]") -> None:
        if self._transfer is transfer:
            self._transfer = None


# One turn per project with a sync under way. It leaves with its last user.
_turns: WeakValueDictionary[UUID, _Turn] = WeakValueDictionary()


def github_project_sync_job_id(project_id: object) -> str:
    """arq job id for a per-project push sync.

    One queued-or-running sync per project: a burst of pushes collapses into one
    job (the queued job fetches the latest remote state anyway), and two push
    syncs of the same repository never run concurrently. The task keeps no
    result, so the id frees as soon as the job finishes.
    """
    return f"github-push-sync:{project_id}"


async def sync_github_project(
    integration: GitHubIntegration,
    pat: str,
    git_service: BareGitRepositoryService,
    db: AsyncSession,
    outbound_only: bool | None = None,
) -> dict[str, str | int | bool]:
    """Sync a single project with its GitHub remote.

    In OUTBOUND-ONLY mode (the default, R16/KD6) the local bare repository is
    canonical and the mirror is downstream: the system identity pushes history
    out, and GitHub-side changes never enter the canonical repository. Fetching
    is retained purely to detect divergence; the fast-forward and merge branches
    are unreachable. A remote that has moved ahead is reported as
    ``sync_status="diverged"`` for an operator to resolve, with the canonical
    repository untouched.

    This closes the review-bypass hole: without it, a change merged directly on
    GitHub would sync back into the canonical ontology, around the suggestion
    pipeline and its trust ladder entirely.

    Setting ``outbound_only=False`` (or ``GITHUB_MIRROR_OUTBOUND_ONLY=false``)
    restores the legacy bidirectional behavior.

    Args:
        integration: GitHubIntegration model instance
        pat: Token authenticating the push (system mirror identity, or the
            deprecated per-user PAT fallback)
        git_service: Git service for repo operations
        db: Database session for updating integration status
        outbound_only: Override the configured direction for this call

    Returns:
        Dict with sync result details
    """
    # The five-minute sweep and a push webhook can both sync one project. Their network
    # calls run in threads, and git refuses one of two that move the same ref at once,
    # which would show a healthy mirror as failed. Let the second wait instead.
    turn = _turns.setdefault(integration.project_id, _Turn())
    async with turn:
        # The sync before this one may have stored a result after this row was loaded.
        await db.refresh(integration, ["sync_status", "sync_error"])
        return await _sync_alone(integration, pat, git_service, db, outbound_only, turn)


async def _sync_alone(
    integration: GitHubIntegration,
    pat: str,
    git_service: BareGitRepositoryService,
    db: AsyncSession,
    outbound_only: bool | None,
    turn: _Turn,
) -> dict[str, str | int | bool]:
    """Sync one project that no other sync in this process is working on."""
    project_id = integration.project_id
    branch = integration.default_branch or "main"
    if outbound_only is None:
        outbound_only = settings.github_mirror_outbound_only

    try:
        authorization = await authorize_integration_target(
            db, integration, operation="GitHub synchronization"
        )
    except DemoTargetDenied as exc:
        integration.sync_status = "error"
        integration.sync_error = str(exc)
        await db.commit()
        return {"status": "error", "reason": "target_refused"}
    if authorization.token and not secrets.compare_digest(pat, authorization.token):
        integration.sync_status = "error"
        integration.sync_error = "GitHub synchronization refused: wrong credential class"
        await db.commit()
        return {"status": "error", "reason": "credential_refused"}

    # Check if repository exists
    if not git_service.repository_exists(project_id):
        integration.sync_status = "error"
        integration.sync_error = "Local git repository not found"
        await db.commit()
        return {"status": "error", "reason": "no_repo"}

    try:
        integration.sync_status = "syncing"
        await db.commit()

        repo = git_service.get_repository(project_id)

        # Fetch from remote. Network calls run in a thread: they block, and the worker's
        # other jobs share this event loop.
        if not await turn.run(repo.fetch, token=pat):
            integration.sync_status = "error"
            integration.sync_error = "Failed to fetch from remote"
            await db.commit()
            return {"status": "error", "reason": "fetch_failed"}

        # Every local writer moves this branch under its write lock. Hold it
        # from reading the local ref through moving it, so a save that lands
        # meanwhile is neither overwritten nor reported as a merge conflict.
        # Committing releases it before any push, which needs no lock.
        async with branch_write_lock(db, project_id, branch):
            # Compare local and remote refs
            local_ref_name = f"refs/heads/{branch}"
            remote_ref_name = f"refs/remotes/origin/{branch}"

            pygit2_repo = repo.repo

            try:
                local_oid = pygit2_repo.references[local_ref_name].target
            except KeyError:
                # "Idle" would read as a working mirror that in fact copies nothing.
                integration.sync_status = "error"
                integration.sync_error = (
                    f'Nothing was sent to GitHub, because this project has no branch "{branch}". '
                    "Create it, or choose another branch in the GitHub settings."
                )
                await db.commit()
                return {"status": "error", "reason": "no_local_branch"}

            try:
                remote_oid = pygit2_repo.references[remote_ref_name].target
            except KeyError:
                # Remote branch doesn't exist yet — push local
                await db.commit()  # Release the branch lock; a push moves no local ref.
                if await turn.run(
                    repo.push,
                    branch=branch,
                    token=pat,
                    target_authorization=authorization.capability,
                ):
                    integration.sync_status = "idle"
                    integration.sync_error = None
                    integration.last_sync_at = datetime.now(UTC)
                    await db.commit()
                    return {"status": "pushed", "reason": "new_remote_branch"}
                else:
                    integration.sync_status = "error"
                    integration.sync_error = "Failed to push to remote"
                    await db.commit()
                    return {"status": "error", "reason": "push_failed"}

            if local_oid == remote_oid:
                # Already in sync
                integration.sync_status = "idle"
                integration.sync_error = None
                integration.last_sync_at = datetime.now(UTC)
                await db.commit()
                return {"status": "idle", "reason": "up_to_date"}

            # Check divergence
            ahead, behind = pygit2_repo.ahead_behind(local_oid, remote_oid)

            if outbound_only and behind > 0:
                # R16: the canonical repository is never advanced from the mirror,
                # whether the remote is simply ahead or genuinely diverged. Report
                # it and leave the local refs alone.
                integration.sync_status = "diverged"
                # Whoever reads the integration gets the current details and the way out
                # from ``mirror_divergence``.
                integration.sync_error = (
                    f"GitHub's branch {branch} has {behind} commit(s) that this project does "
                    "not have. The mirror is outbound-only, so GitHub gets no updates."
                )
                await db.commit()
                logger.warning(
                    "Outbound-only mirror for project %s is behind by %s commit(s) — "
                    "canonical repository left untouched",
                    project_id,
                    behind,
                )
                return {"status": "diverged", "ahead": ahead, "behind": behind}

            if behind > 0 and ahead == 0:
                # Remote is ahead, local is not — fast-forward
                pygit2_repo.references[local_ref_name].set_target(remote_oid)
                await enqueue_change_history(project_id, branch)
                integration.sync_status = "idle"
                integration.sync_error = None
                integration.last_sync_at = datetime.now(UTC)
                await db.commit()
                return {"status": "pulled", "behind": behind}

            elif ahead > 0 and behind == 0:
                # Local is ahead — push
                await db.commit()  # Release the branch lock; a push moves no local ref.
                if await turn.run(
                    repo.push,
                    branch=branch,
                    token=pat,
                    target_authorization=authorization.capability,
                ):
                    integration.sync_status = "idle"
                    integration.sync_error = None
                    integration.last_sync_at = datetime.now(UTC)
                    await db.commit()
                    return {"status": "pushed", "ahead": ahead}
                else:
                    integration.sync_status = "error"
                    integration.sync_error = "Failed to push to remote"
                    await db.commit()
                    return {"status": "error", "reason": "push_failed"}

            else:
                # Diverged — attempt merge
                local_commit_oid = cast(pygit2.Oid, local_oid)
                remote_commit_oid = cast(pygit2.Oid, remote_oid)
                merge_result = _try_merge(pygit2_repo, local_commit_oid, remote_commit_oid, branch)
                if merge_result["conflict"]:
                    integration.sync_status = "conflict"
                    integration.sync_error = cast(
                        "str | None", merge_result.get("error", "Merge conflict detected")
                    )
                    await db.commit()
                    return {"status": "conflict", "ahead": ahead, "behind": behind}

                await enqueue_change_history(project_id, branch)
                # Merge succeeded — push the merge commit
                await db.commit()  # Release the branch lock; a push moves no local ref.
                if await turn.run(
                    repo.push,
                    branch=branch,
                    token=pat,
                    target_authorization=authorization.capability,
                ):
                    integration.sync_status = "idle"
                    integration.sync_error = None
                    integration.last_sync_at = datetime.now(UTC)
                    await db.commit()
                    return {"status": "merged_and_pushed", "ahead": ahead, "behind": behind}
                else:
                    integration.sync_status = "error"
                    integration.sync_error = "Merge succeeded but push failed"
                    await db.commit()
                    return {"status": "error", "reason": "post_merge_push_failed"}

    except Exception as e:
        logger.exception(f"Sync failed for project {project_id}: {e}")
        integration.sync_status = "error"
        # The project's owners and admins read this; the log keeps the details.
        integration.sync_error = "Synchronization failed unexpectedly"
        await db.commit()
        return {"status": "error", "reason": str(e)}


def _try_merge(
    repo: pygit2.Repository,
    local_oid: pygit2.Oid,
    remote_oid: pygit2.Oid,
    branch: str,
) -> dict[str, bool | str]:
    """Attempt a merge of diverged branches.

    Returns dict with 'conflict' boolean and optional 'error' message.
    """
    try:
        merge_index = repo.merge_commits(local_oid, remote_oid)
        if merge_index.conflicts:
            conflict_paths = []
            for conflict in merge_index.conflicts:
                # conflict is (ancestor, ours, theirs) — any may be None
                for entry in conflict:
                    if entry is not None:
                        conflict_paths.append(entry.path)
                        break
            return {
                "conflict": True,
                "error": f"Conflicting files: {', '.join(set(conflict_paths))}",
            }

        # Write merged tree
        merged_tree_oid = merge_index.write_tree(repo)

        # Create merge commit
        local_commit = cast(pygit2.Commit, repo.get(local_oid))
        remote_commit = cast(pygit2.Commit, repo.get(remote_oid))
        from ontokit.core.constants import (
            ONTOKIT_SYNC_COMMITTER_EMAIL,
            ONTOKIT_SYNC_COMMITTER_NAME,
        )

        sig = pygit2.Signature(ONTOKIT_SYNC_COMMITTER_NAME, ONTOKIT_SYNC_COMMITTER_EMAIL)
        repo.create_commit(
            f"refs/heads/{branch}",
            sig,
            sig,
            f"Merge remote-tracking branch 'origin/{branch}' into {branch}",
            merged_tree_oid,
            [local_commit.id, remote_commit.id],
        )
        return {"conflict": False}

    except Exception as e:
        return {"conflict": True, "error": f"Merge failed: {e}"}
