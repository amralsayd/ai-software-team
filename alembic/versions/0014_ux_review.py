"""Phase 3: UX review evidence, UX spec status and history, requirement changes and their UX impact."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0014_ux_review"
down_revision = "0013_releases"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.add_column("task_reviews", sa.Column("evidence", sa.JSON(), nullable=False, server_default="{}"))
    op.add_column("ux_specs", sa.Column("status", sa.String(20), nullable=False, server_default="current"))
    op.add_column("ux_specs", sa.Column("history", sa.JSON(), nullable=False, server_default="[]"))
    op.create_table(
        "requirement_changes",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("requirement_id", UUID, sa.ForeignKey("requirements.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workflow_run_id", UUID, sa.ForeignKey("workflow_runs.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("before", sa.JSON(), nullable=False),
        sa.Column("after", sa.JSON(), nullable=False),
        sa.Column("impact", sa.JSON(), nullable=False),
        sa.Column("proposal", sa.JSON(), nullable=False),
        sa.Column("applied", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("created_by", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_requirement_changes_project_id", "requirement_changes", ["project_id"])
    op.create_index("ix_requirement_changes_requirement_id", "requirement_changes", ["requirement_id"])


def downgrade():
    op.drop_index("ix_requirement_changes_requirement_id", table_name="requirement_changes")
    op.drop_index("ix_requirement_changes_project_id", table_name="requirement_changes")
    op.drop_table("requirement_changes")
    op.drop_column("ux_specs", "history")
    op.drop_column("ux_specs", "status")
    op.drop_column("task_reviews", "evidence")
