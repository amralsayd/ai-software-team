"""Add project source import metadata."""
from alembic import op
import sqlalchemy as sa

revision = "0002_project_import"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("projects", sa.Column("source_type", sa.String(30), nullable=True))
    op.add_column("projects", sa.Column("repository_url", sa.Text(), nullable=True))
    op.add_column("projects", sa.Column("repository_branch", sa.String(255), nullable=True))
    op.add_column("projects", sa.Column("workspace_path", sa.Text(), nullable=True))
    op.add_column("projects", sa.Column("import_status", sa.String(30), nullable=False, server_default="not_imported"))
    op.add_column("projects", sa.Column("source_metadata", sa.JSON(), nullable=False, server_default="{}"))

def downgrade():
    op.drop_column("projects", "source_metadata")
    op.drop_column("projects", "import_status")
    op.drop_column("projects", "workspace_path")
    op.drop_column("projects", "repository_branch")
    op.drop_column("projects", "repository_url")
    op.drop_column("projects", "source_type")
