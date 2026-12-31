"""The models chosen for a sprint: every agent that works on its tasks (developers, reviewers, Tester) uses them."""
from alembic import op
import sqlalchemy as sa

revision = "0030_sprint_models"
down_revision = "0029_project_versions"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("sprints", sa.Column("models", sa.JSON(), nullable=False, server_default="{}"))


def downgrade():
    op.drop_column("sprints", "models")
