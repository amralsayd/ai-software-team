"""Project versions: each made from the previous version plus chosen done tasks (a sprint's, or epics, stories, tasks)."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0029_project_versions"
down_revision = "0028_task_agent_choice"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "project_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("projects.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("base_version_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("project_versions.id", ondelete="SET NULL")),
        sa.Column("task_keys", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("chosen", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("log", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("commit_sha", sa.String(64)),
        sa.Column("tag", sa.String(80)),
        sa.Column("snapshot_path", sa.Text()),
        sa.Column("error", sa.Text()),
        sa.Column("created_by", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("project_id", "number", name="uq_project_versions_number"),
    )


def downgrade():
    op.drop_table("project_versions")
