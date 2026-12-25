"""Check and keep the repository path of a project's ontology."""

from uuid import UUID

from ontokit.git import GitRepositoryService
from ontokit.models.project import Project
from ontokit.models.pull_request import GitHubIntegration


def repository_lacks_file(git: GitRepositoryService, project_id: UUID, path: str) -> bool:
    """Tell whether an existing repository has no readable file at this path."""
    if not git.repository_exists(project_id):
        return False
    branch = git.get_default_branch(project_id)
    try:
        git.get_file_at_version(project_id, path, branch)
    except (KeyError, ValueError, AttributeError, TypeError):
        # The last two mean that the path names a folder, or runs through a file.
        return True
    return False


def keep_connection_path(
    project: Project, integration: GitHubIntegration, git: GitRepositoryService
) -> None:
    """Store the path a GitHub connection names, before that connection is removed.

    A path that the repository lacks never worked, so it goes with its connection.
    """
    path = integration.turtle_file_path or integration.ontology_file_path
    if path and not repository_lacks_file(git, project.id, path):
        project.git_file_path = path
