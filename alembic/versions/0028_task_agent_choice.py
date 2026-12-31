"""Per-task agent and model chosen by the owner (who implements the task)."""
from alembic import op
import sqlalchemy as sa

revision = "0028_task_agent_choice"
down_revision = "0027_task_inputs"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tasks", sa.Column("agent_choice", sa.JSON(), nullable=False, server_default="{}"))


def downgrade():
    op.drop_column("tasks", "agent_choice")
