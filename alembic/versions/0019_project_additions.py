"""Features and requirements the owner adds from the Idea page."""
from alembic import op
import sqlalchemy as sa

revision = "0019_project_additions"
down_revision = "0018_project_machine_name"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("projects", sa.Column("additions", sa.JSON(), nullable=False, server_default="[]"))


def downgrade():
    op.drop_column("projects", "additions")
