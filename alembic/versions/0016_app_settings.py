"""Runtime platform settings (simulation failure scenarios)."""
from alembic import op
import sqlalchemy as sa

revision = "0016_app_settings"
down_revision = "0015_users_roles"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(80), primary_key=True),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("updated_by", sa.String(120), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade():
    op.drop_table("app_settings")
