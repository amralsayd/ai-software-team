"""Stack profiles: the platform's catalog of technologies it can build environments for, made on demand."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0035_stack_profiles"
down_revision = "0034_knowledge_part"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "stack_profiles",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("key", sa.String(40), nullable=False, unique=True),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("product", sa.String(60), nullable=False, server_default=""),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("rules", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("deliverable", sa.String(40), nullable=False, server_default="other"),
        sa.Column("dockerfile", sa.Text(), nullable=False, server_default=""),
        sa.Column("image", sa.String(200), nullable=False, server_default=""),
        sa.Column("writable", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("memory_mb", sa.Integer(), nullable=False, server_default="2048"),
        sa.Column("install_command", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("test_command", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("create_commands", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("hello_files", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("started_marker", sa.String(200), nullable=False, server_default=""),
        sa.Column("build", sa.JSON(), nullable=True),
        sa.Column("run", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("limits", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("source", sa.String(20), nullable=False, server_default="agent"),
        sa.Column("request", sa.Text(), nullable=False, server_default=""),
        sa.Column("log", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("created_by", sa.String(120), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade():
    op.drop_table("stack_profiles")
