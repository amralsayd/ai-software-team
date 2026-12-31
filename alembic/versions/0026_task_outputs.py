"""Task outputs: what a task produced (chosen designs, development result), recorded with it for dependent tasks."""
from alembic import op
import sqlalchemy as sa

revision = "0026_task_outputs"
down_revision = "0025_design_roles"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tasks", sa.Column("outputs", sa.JSON(), nullable=False, server_default="{}"))


def downgrade():
    op.drop_column("tasks", "outputs")
