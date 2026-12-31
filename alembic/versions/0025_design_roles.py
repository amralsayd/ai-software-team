"""Design roles: each design variant records the role that made it (Graphic, UX (task) or UI Designer)."""
from alembic import op
import sqlalchemy as sa

revision = "0025_design_roles"
down_revision = "0024_graphic_design"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("design_assets", sa.Column("role", sa.String(40), nullable=False, server_default="graphic_designer"))


def downgrade():
    op.drop_column("design_assets", "role")
