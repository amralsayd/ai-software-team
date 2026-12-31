"""When epics, stories and tasks were last changed (updated_at), filled for existing items from their history: task
status changes and the audit log."""
from alembic import op
import sqlalchemy as sa

revision = "0032_backlog_updated_at"
down_revision = "0031_project_code"
branch_labels = None
depends_on = None

TABLES = ("features", "user_stories", "tasks")


def upgrade():
    for table in TABLES:
        op.add_column(table, sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                                       server_default=sa.func.now()))
        op.execute(f"""
            UPDATE {table} t SET updated_at = GREATEST(t.created_at,
                COALESCE((SELECT max(a.created_at) FROM audit_logs a WHERE a.entity_id = t.id::text), t.created_at))""")
    op.execute("""
        UPDATE tasks t SET updated_at = GREATEST(t.updated_at,
            COALESCE((SELECT max(e.created_at) FROM task_events e WHERE e.task_id = t.id), t.updated_at))""")


def downgrade():
    for table in TABLES:
        op.drop_column(table, "updated_at")
