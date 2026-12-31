"""Sprints, task assignment and the task-event history of the task state machine."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0010_sprints_task_flow"
down_revision = "0009_project_language"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.create_table(
        "sprints",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key", sa.String(20), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("capacity_points", sa.Integer(), nullable=False),
        sa.Column("length_days", sa.Integer(), nullable=False),
        sa.Column("start_date", sa.DateTime(timezone=True)),
        sa.Column("end_date", sa.DateTime(timezone=True)),
        sa.Column("workflow_run_id", UUID, sa.ForeignKey("workflow_runs.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("project_id", "key", name="uq_sprints_project_key"),
    )
    op.create_index("ix_sprints_project_id", "sprints", ["project_id"])
    op.add_column("tasks", sa.Column("sprint_id", UUID, sa.ForeignKey("sprints.id", ondelete="SET NULL")))
    op.create_index("ix_tasks_sprint_id", "tasks", ["sprint_id"])
    op.add_column("tasks", sa.Column("assignee", sa.String(120)))
    op.add_column("tasks", sa.Column("previous_status", sa.String(30)))
    op.add_column("tasks", sa.Column("status_reason", sa.Text()))
    op.create_table(
        "task_events",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", UUID, sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("from_status", sa.String(30), nullable=False),
        sa.Column("to_status", sa.String(30), nullable=False),
        sa.Column("actor", sa.String(120), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_task_events_project_id", "task_events", ["project_id"])
    op.create_index("ix_task_events_task_id", "task_events", ["task_id"])


def downgrade():
    op.drop_table("task_events")
    for column in ("status_reason", "previous_status", "assignee"):
        op.drop_column("tasks", column)
    op.drop_index("ix_tasks_sprint_id", table_name="tasks")
    op.drop_column("tasks", "sprint_id")
    op.drop_table("sprints")
