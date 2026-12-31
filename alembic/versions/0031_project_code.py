"""How a project's code is kept: work mode (isolated in Docker or directly in the project folder), its sub-projects
(each its own folder and Git repository) and how to run them; and the sub-project a task works in."""
from alembic import op
import sqlalchemy as sa

revision = "0031_project_code"
down_revision = "0030_sprint_models"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("projects", sa.Column("code_settings", sa.JSON(), nullable=False, server_default="{}"))
    op.add_column("tasks", sa.Column("part", sa.String(60), nullable=True))


def downgrade():
    op.drop_column("tasks", "part")
    op.drop_column("projects", "code_settings")
