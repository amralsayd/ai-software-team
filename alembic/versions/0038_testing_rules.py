"""Testing rules: by technology, topic and priority; platform rules with per-project overrides and own rules."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0038_testing_rules"
down_revision = "0035_stack_profiles"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "testing_rules",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("project_id", UUID(as_uuid=True), sa.ForeignKey("projects.id", ondelete="CASCADE"), index=True),
        sa.Column("key", sa.String(80)),
        sa.Column("overrides_id", UUID(as_uuid=True), sa.ForeignKey("testing_rules.id", ondelete="CASCADE")),
        sa.Column("technology", sa.String(40), nullable=False),
        sa.Column("category", sa.String(80), nullable=False, server_default=""),
        sa.Column("tier", sa.String(20), nullable=False, server_default="basic"),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("roles", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("source", sa.String(20), nullable=False, server_default="platform"),
        sa.Column("evidence", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("created_by", sa.String(120), nullable=False, server_default="platform"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_testing_rules_platform_key", "testing_rules", ["key"], unique=True,
                    postgresql_where=sa.text("project_id IS NULL"))


def downgrade():
    op.drop_index("ix_testing_rules_platform_key", table_name="testing_rules")
    op.drop_table("testing_rules")
