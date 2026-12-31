"""Project knowledge per level: a line belongs to the whole project (part empty) or to one sub-project."""
from alembic import op
import sqlalchemy as sa

revision = "0034_knowledge_part"
down_revision = "0033_project_knowledge"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("project_knowledge", sa.Column("part", sa.String(40), nullable=True))


def downgrade():
    op.drop_column("project_knowledge", "part")
