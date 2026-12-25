"""Project and ProjectMember database models."""

import os
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

if TYPE_CHECKING:
    from ontokit.models.demo_generation import DemoGeneration
    from ontokit.models.join_request import JoinRequest
    from ontokit.models.lint import LintRun
    from ontokit.models.lint_config import ProjectLintConfig
    from ontokit.models.normalization import NormalizationRun
    from ontokit.models.pull_request import GitHubIntegration, PullRequest
    from ontokit.models.suggestion_session import SuggestionSession

from ontokit.core.database import Base


class Project(Base):
    """Project model for organizing ontologies and collaborations."""

    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_public: Mapped[bool] = mapped_column(Boolean, default=False)
    is_demo: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    demo_source_project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="RESTRICT"), nullable=True
    )
    demo_generation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("demo_generations.id", ondelete="RESTRICT"), nullable=True
    )
    demo_commit_hash: Mapped[str | None] = mapped_column(String(40), nullable=True)
    owner_id: Mapped[str] = mapped_column(String(255), nullable=False)  # Zitadel user ID
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now()
    )

    # Import-related fields (optional, only set when project was created via import)
    source_file_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    ontology_iri: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # Ontology path in the git repository, kept when a GitHub connection that named
    # it is removed. A connection's own path wins while it exists.
    git_file_path: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # Label preferences for ontology display (JSON array)
    # Format: ["rdfs:label@en", "rdfs:label@it", "rdfs:label", "skos:prefLabel@en"]
    label_preferences: Mapped[str | None] = mapped_column(String(2000), nullable=True)

    # Normalization report from initial import (JSON object)
    # Contains details about format conversion, prefix changes, etc.
    normalization_report: Mapped[str | None] = mapped_column(Text, nullable=True)

    # PR workflow settings
    # 0 = no approval required, 1+ = minimum number of approvals before merge
    pr_approval_required: Mapped[int] = mapped_column(Integer, default=0)

    # Contribution trust ladder settings. Auto-accept remains opt-in so existing
    # projects keep their pre-ladder behavior until an owner enables it.
    trust_promotion_threshold: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default="5"
    )
    auto_accept_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    auto_accept_quiet_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=7, server_default="7"
    )

    # Relationships
    members: Mapped[list["ProjectMember"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    pull_requests: Mapped[list["PullRequest"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    github_integration: Mapped["GitHubIntegration | None"] = relationship(
        back_populates="project", cascade="all, delete-orphan", uselist=False
    )
    demo_source_project: Mapped["Project | None"] = relationship(
        remote_side=[id], foreign_keys=[demo_source_project_id]
    )
    demo_generation: Mapped["DemoGeneration | None"] = relationship(
        back_populates="projects", foreign_keys=[demo_generation_id]
    )
    lint_runs: Mapped[list["LintRun"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    normalization_runs: Mapped[list["NormalizationRun"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    join_requests: Mapped[list["JoinRequest"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    suggestion_sessions: Mapped[list["SuggestionSession"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    lint_config: Mapped["ProjectLintConfig | None"] = relationship(
        back_populates="project", cascade="all, delete-orphan", uselist=False
    )

    def __repr__(self) -> str:
        return f"<Project(id={self.id}, name={self.name!r}, is_public={self.is_public})>"

    __table_args__ = (
        UniqueConstraint(
            "demo_source_project_id",
            "demo_generation_id",
            name="uq_projects_demo_source_generation",
        ),
    )


def get_git_ontology_path(project: Project) -> str:
    """Get the actual file path within the git repo for a project's ontology.

    Checks the GitHub integration's turtle_file_path / ontology_file_path first,
    then the path a removed integration left behind, then the basename of
    source_file_path, and finally "ontology.ttl".
    """
    if project.github_integration:
        path = (
            project.github_integration.turtle_file_path
            or project.github_integration.ontology_file_path
        )
        if path:
            return path
    if project.git_file_path:
        return project.git_file_path
    if project.source_file_path:
        return os.path.basename(project.source_file_path)
    return "ontology.ttl"


class ProjectMember(Base):
    """Project member model for managing access to private projects."""

    __tablename__ = "project_members"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(String(255), nullable=False)  # Zitadel user ID
    role: Mapped[str] = mapped_column(String(50), default="viewer")  # owner, admin, editor, viewer
    preferred_branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Allows a trusted editor to self-merge structural PRs without peer review (default: off)
    can_self_merge_structural: Mapped[bool] = mapped_column(Boolean, default=False)
    # Materialized trust plus a sticky administrator override. Automatic
    # promotion may only update members whose override remains ``none``.
    is_trusted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    trust_override: Mapped[str] = mapped_column(
        String(20), nullable=False, default="none", server_default="none"
    )
    trust_granted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    trust_granted_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    project: Mapped["Project"] = relationship(back_populates="members")

    __table_args__ = (UniqueConstraint("project_id", "user_id", name="uq_project_member"),)

    def __repr__(self) -> str:
        return f"<ProjectMember(project_id={self.project_id}, user_id={self.user_id!r}, role={self.role!r})>"
