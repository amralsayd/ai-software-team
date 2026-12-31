"""Project brief, links, images, and the idea-analysis (inception) gate."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0008_project_brief_inception"
down_revision = "0007_skills_provenance"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("projects", sa.Column("brief", sa.JSON(), nullable=False, server_default="{}"))
    op.add_column("projects", sa.Column("links", sa.JSON(), nullable=False, server_default="[]"))
    # Existing projects predate the idea-analysis stage, so they are marked as skipped.
    op.add_column("projects", sa.Column("inception_status", sa.String(30), nullable=False, server_default="skipped"))
    op.create_table(
        "project_assets",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("media_type", sa.String(60), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("caption", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_project_assets_project_id", "project_assets", ["project_id"])


def downgrade():
    op.drop_table("project_assets")
    for column in ("inception_status", "links", "brief"):
        op.drop_column("projects", column)
