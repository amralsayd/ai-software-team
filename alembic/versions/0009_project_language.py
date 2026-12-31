"""Project language (the language agents write in)."""
from alembic import op
import sqlalchemy as sa

revision = "0009_project_language"
down_revision = "0008_project_brief_inception"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("projects", sa.Column("language", sa.String(5), nullable=False, server_default="en"))


def downgrade():
    op.drop_column("projects", "language")
