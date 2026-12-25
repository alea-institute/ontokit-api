"""Remember the ontology's repository path after a GitHub connection is removed."""

import sqlalchemy as sa

from alembic import op

revision = "d5f7b9c1e3a5"
down_revision = "c4e6a8b0d2f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("git_file_path", sa.String(500), nullable=True))


def downgrade() -> None:
    op.drop_column("projects", "git_file_path")
