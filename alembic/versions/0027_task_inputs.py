"""Linked inputs: attachments of other tasks (designs) the owner links to a task as input."""
from alembic import op
import sqlalchemy as sa

revision = "0027_task_inputs"
down_revision = "0026_task_outputs"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tasks", sa.Column("inputs", sa.JSON(), nullable=False, server_default="[]"))


def downgrade():
    op.drop_column("tasks", "inputs")
