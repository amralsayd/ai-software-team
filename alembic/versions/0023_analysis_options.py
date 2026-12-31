"""Project analysis options: the QA level and the analysis agents to skip."""
from alembic import op
import sqlalchemy as sa

revision = "0023_analysis_options"
down_revision = "0022_backlog_phases"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("projects", sa.Column("analysis_options", sa.JSON(), nullable=False, server_default="{}"))


def downgrade():
    op.drop_column("projects", "analysis_options")
