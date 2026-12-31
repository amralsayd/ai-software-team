"""Project knowledge: architecture, database, coding standards, decisions and pitfalls that the agents add when a task
is done (and the owner edits); every agent receives what concerns it. A developer's notes wait on its execution."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0033_project_knowledge"
down_revision = "0032_backlog_updated_at"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "project_knowledge",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("project_id", UUID(as_uuid=True), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False,
                  index=True),
        sa.Column("section", sa.String(30), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("source", sa.String(60), nullable=False),
        sa.Column("task_key", sa.String(20), nullable=True),
        sa.Column("created_by", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.add_column("task_executions", sa.Column("knowledge", sa.JSON(), nullable=False, server_default="[]"))


def downgrade():
    op.drop_column("task_executions", "knowledge")
    op.drop_table("project_knowledge")
