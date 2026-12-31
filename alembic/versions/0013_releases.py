"""Phase 7: releases of a sprint to GitHub (or the simulated remote)."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0013_releases"
down_revision = "0012_quality"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.create_table(
        "releases",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sprint_id", UUID, sa.ForeignKey("sprints.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workflow_run_id", UUID, sa.ForeignKey("workflow_runs.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("mode", sa.String(20), nullable=False),
        sa.Column("repository", sa.String(200)),
        sa.Column("credential_id", UUID, sa.ForeignKey("repository_credentials.id", ondelete="SET NULL")),
        sa.Column("base_branch", sa.String(200)),
        sa.Column("head_branch", sa.String(200), nullable=False),
        sa.Column("head_sha", sa.String(64)),
        sa.Column("merge_sha", sa.String(64)),
        sa.Column("create_issues", sa.Boolean(), nullable=False),
        sa.Column("issues", sa.JSON(), nullable=False),
        sa.Column("pr_number", sa.Integer()),
        sa.Column("pr_url", sa.Text()),
        sa.Column("task_keys", sa.JSON(), nullable=False),
        sa.Column("devops", sa.JSON(), nullable=False),
        sa.Column("local_checks", sa.JSON(), nullable=False),
        sa.Column("secret_findings", sa.JSON(), nullable=False),
        sa.Column("ci_checks", sa.JSON(), nullable=False),
        sa.Column("notes_md", sa.Text(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("created_by", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_releases_project_id", "releases", ["project_id"])
    op.create_index("ix_releases_sprint_id", "releases", ["sprint_id"])


def downgrade():
    op.drop_index("ix_releases_sprint_id", table_name="releases")
    op.drop_index("ix_releases_project_id", table_name="releases")
    op.drop_table("releases")
