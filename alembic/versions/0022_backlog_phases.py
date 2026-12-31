"""Delivery phases plan backlog epics and suggest sprints; plans remember the sprint capacity used."""
from alembic import op
import sqlalchemy as sa

revision = "0022_backlog_phases"
down_revision = "0021_delivery_plans"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("delivery_phases", sa.Column("epic_keys", sa.JSON(), nullable=False, server_default="[]"))
    op.add_column("delivery_phases", sa.Column("sprint_suggestions", sa.JSON(), nullable=False, server_default="[]"))
    op.add_column("delivery_plans", sa.Column("sprint_capacity", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("delivery_plans", "sprint_capacity")
    op.drop_column("delivery_phases", "sprint_suggestions")
    op.drop_column("delivery_phases", "epic_keys")
