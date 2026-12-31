"""Add encrypted repository credentials and background import progress."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0004_credentials_import_jobs"
down_revision = "0003_audit_logs"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "repository_credentials",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("host", sa.String(100), nullable=False),
        sa.Column("token_encrypted", sa.Text(), nullable=False),
        sa.Column("token_hint", sa.String(8), nullable=False),
        sa.Column("created_by", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
    )
    op.add_column("projects", sa.Column("import_stage", sa.String(30), nullable=True))
    op.add_column("projects", sa.Column("import_progress", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("projects", sa.Column("import_error", sa.Text(), nullable=True))
    op.add_column("projects", sa.Column("credential_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_projects_credential_id", "projects", "repository_credentials",
                          ["credential_id"], ["id"], ondelete="SET NULL")
    op.execute("UPDATE projects SET import_stage = 'done', import_progress = 100 WHERE import_status = 'ready'")


def downgrade():
    op.drop_constraint("fk_projects_credential_id", "projects", type_="foreignkey")
    op.drop_column("projects", "credential_id")
    op.drop_column("projects", "import_error")
    op.drop_column("projects", "import_progress")
    op.drop_column("projects", "import_stage")
    op.drop_table("repository_credentials")
