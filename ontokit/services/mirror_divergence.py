"""Explain a GitHub mirror that has fallen out of step, and what settles it.

An outbound-only mirror never takes GitHub's commits in, so one merge made on GitHub stops
it for good. This module only reads; it changes neither side.
"""

import asyncio

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ontokit.git.bare_repository import BareGitRepositoryService, RemoteLead
from ontokit.models.pull_request import GitHubIntegration, PRStatus, PullRequest
from ontokit.models.suggestion_session import SuggestionSession, SuggestionSessionStatus
from ontokit.schemas.pull_request import MirrorDivergence
from ontokit.services.pull_request_service import merged_by_github


async def describe_divergence(
    db: AsyncSession, git_service: BareGitRepositoryService, integration: GitHubIntegration
) -> tuple[MirrorDivergence, str] | None:
    """Compare both sides as of the last fetch; return the state and a text for the admin.

    Answers None when nothing is missing any more, or the two cannot be compared.
    """
    project_id, branch = integration.project_id, integration.default_branch or "main"

    def compare() -> RemoteLead | None:
        if not git_service.repository_exists(project_id):
            return None
        return git_service.get_repository(project_id).remote_lead(branch)

    lead = await asyncio.to_thread(compare)
    if lead is None:
        return None

    waiting = await _pull_requests_merged_only_on_github(db, integration, branch)
    if waiting:
        state = "edits_waiting"
    elif lead.adds_nothing:
        state = "same_content"
    else:
        state = "commits_only_on_github"
    divergence = MirrorDivergence.model_validate(
        {
            "state": state,
            "pull_requests": waiting,
            "commits_only_on_github": lead.commits,
            "reset_to": lead.common_commit,
        }
    )
    return divergence, _explain(divergence, branch)


async def _pull_requests_merged_only_on_github(
    db: AsyncSession, integration: GitHubIntegration, branch: str
) -> list[int]:
    """List what someone can still merge or approve here to bring GitHub's edits in."""
    undecided = exists().where(
        SuggestionSession.pr_id == PullRequest.id,
        SuggestionSession.status.in_(
            [
                SuggestionSessionStatus.SUBMITTED.value,
                SuggestionSessionStatus.AUTO_SUBMITTED.value,
                SuggestionSessionStatus.CHANGES_REQUESTED.value,
            ]
        ),
    )
    rows = await db.scalars(
        select(PullRequest.pr_number)
        .where(
            PullRequest.project_id == integration.project_id,
            PullRequest.target_branch == branch,
            merged_by_github(),
            or_(
                PullRequest.status == PRStatus.OPEN.value,
                # A suggestion's pull request reads as merged while its approval is due.
                and_(PullRequest.status == PRStatus.MERGED.value, undecided),
            ),
        )
        .order_by(PullRequest.pr_number)
    )
    return list(rows)


def _explain(divergence: MirrorDivergence, branch: str) -> str:
    if divergence.state == "edits_waiting":
        numbers = ", ".join(f"#{number}" for number in divergence.pull_requests)
        return (
            f"GitHub merged {numbers}, but the edits are not in this project, so GitHub gets no "
            "updates. Merge or approve each of them here first."
        )
    if divergence.reset_to is None:
        reset = (
            "The two share no history, so connect an empty repository, or one that holds a "
            "copy of this project."
        )
    else:
        reset = (
            f"On GitHub, reset branch {branch} to commit {divergence.reset_to[:12]}; "
            "the next sync then updates it."
        )
    if divergence.state == "same_content":
        return (
            f"This project has everything from GitHub's branch {branch}, but GitHub recorded it "
            f"in different commits, so GitHub gets no updates. {reset}"
        )
    return (
        f"GitHub's branch {branch} has changes that are not in this project (commits: "
        f"{divergence.commits_only_on_github}), so GitHub gets no updates. If this project needs "
        f"them, make them here first, because a reset removes them from GitHub. {reset}"
    )
