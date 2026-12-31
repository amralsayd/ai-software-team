"""Graphic Designer: tasks that need graphics, and the design variants made for them."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0024_graphic_design"
down_revision = "0023_analysis_options"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tasks", sa.Column("needs_graphics", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "design_assets",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("project_id", UUID(as_uuid=True), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("task_id", UUID(as_uuid=True), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("workflow_run_id", UUID(as_uuid=True), sa.ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("variant", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("concept", sa.Text(), nullable=False, server_default=""),
        sa.Column("palette", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("files", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(20), nullable=False, server_default="proposed"),
        sa.Column("decided_by", sa.String(120)),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade():
    op.drop_table("design_assets")
    op.drop_column("tasks", "needs_graphics")
