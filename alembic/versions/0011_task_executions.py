"""Developer-agent executions of tasks: worktree branch, change, tests, commit."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0011_task_executions"
down_revision = "0010_sprints_task_flow"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.create_table(
        "task_executions",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", UUID, sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workflow_run_id", UUID, sa.ForeignKey("workflow_runs.id", ondelete="SET NULL")),
        sa.Column("agent_key", sa.String(60), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("backend", sa.String(20), nullable=False),
        sa.Column("branch", sa.String(120), nullable=False),
        sa.Column("base_commit", sa.String(64)),
        sa.Column("commit_sha", sa.String(64)),
        sa.Column("changed_files", sa.JSON(), nullable=False),
        sa.Column("diff", sa.Text(), nullable=False),
        sa.Column("test_command", sa.JSON(), nullable=False),
        sa.Column("test_output", sa.Text(), nullable=False),
        sa.Column("tests_passed", sa.Boolean()),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("command_log", sa.JSON(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("known_issues", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("started_by", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_task_executions_project_id", "task_executions", ["project_id"])
    op.create_index("ix_task_executions_task_id", "task_executions", ["task_id"])


def downgrade():
    op.drop_index("ix_task_executions_task_id", table_name="task_executions")
    op.drop_index("ix_task_executions_project_id", table_name="task_executions")
    op.drop_table("task_executions")
