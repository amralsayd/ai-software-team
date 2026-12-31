"""Console: the terminal-style log of every run (agent steps, agent CLI output, sandbox commands)."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0020_console_lines"
down_revision = "0019_project_additions"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "console_lines",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("workflow_run_id", UUID(as_uuid=True), sa.ForeignKey("workflow_runs.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("agent_key", sa.String(80), nullable=True),
        sa.Column("stream", sa.String(20), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_console_lines_run", "console_lines", ["workflow_run_id", "id"])


def downgrade():
    op.drop_index("ix_console_lines_run", table_name="console_lines")
    op.drop_table("console_lines")
