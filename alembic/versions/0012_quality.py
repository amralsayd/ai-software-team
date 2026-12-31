"""Phase 6: code and security reviews, the Tester's test runs, and bugs."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0012_quality"
down_revision = "0011_task_executions"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def _common():
    return [sa.Column("id", UUID, primary_key=True),
            sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column("task_id", UUID, sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False)]


def upgrade():
    op.create_table(
        "task_reviews", *_common(),
        sa.Column("execution_id", UUID, sa.ForeignKey("task_executions.id", ondelete="SET NULL")),
        sa.Column("workflow_run_id", UUID, sa.ForeignKey("workflow_runs.id", ondelete="SET NULL")),
        sa.Column("agent_key", sa.String(60), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("findings", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "test_runs", *_common(),
        sa.Column("execution_id", UUID, sa.ForeignKey("task_executions.id", ondelete="SET NULL")),
        sa.Column("workflow_run_id", UUID, sa.ForeignKey("workflow_runs.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("retest", sa.Boolean(), nullable=False),
        sa.Column("test_files", sa.JSON(), nullable=False),
        sa.Column("test_command", sa.JSON(), nullable=False),
        sa.Column("cases", sa.JSON(), nullable=False),
        sa.Column("output", sa.Text(), nullable=False),
        sa.Column("exit_code", sa.Integer()),
        sa.Column("commit_sha", sa.String(64)),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "bugs", *_common(),
        sa.Column("test_run_id", UUID, sa.ForeignKey("test_runs.id", ondelete="SET NULL")),
        sa.Column("key", sa.String(20), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("severity", sa.String(20), nullable=False),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.Column("expected", sa.Text(), nullable=False),
        sa.Column("actual", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("verified_by_test_run_id", UUID, sa.ForeignKey("test_runs.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("project_id", "key"),
    )
    for table in ("task_reviews", "test_runs", "bugs"):
        op.create_index(f"ix_{table}_project_id", table, ["project_id"])
        op.create_index(f"ix_{table}_task_id", table, ["task_id"])


def downgrade():
    for table in ("bugs", "test_runs", "task_reviews"):
        op.drop_index(f"ix_{table}_task_id", table_name=table)
        op.drop_index(f"ix_{table}_project_id", table_name=table)
        op.drop_table(table)
