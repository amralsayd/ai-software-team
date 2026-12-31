"""Skills catalog, agent-skill bindings, skill versions and feedback; provenance of backlog items."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0007_skills_provenance"
down_revision = "0006_history_deliverables"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
PROVENANCE_TABLES = ("features", "user_stories", "acceptance_criteria", "ux_specs", "test_scenarios", "tasks")


def upgrade():
    op.add_column("agent_runs", sa.Column("skills", sa.JSON(), nullable=False, server_default="[]"))
    for table in PROVENANCE_TABLES:
        op.add_column(table, sa.Column("source_agent_run_id", UUID, sa.ForeignKey("agent_runs.id", ondelete="SET NULL")))
    op.create_table(
        "skills",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("scope", sa.String(40), nullable=False),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE")),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("domain", sa.String(60)),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("files", sa.JSON(), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("source_path", sa.Text()),
        sa.Column("parent_skill_id", UUID, sa.ForeignKey("skills.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("scope", "name", name="uq_skills_scope_name"),
    )
    op.create_index("ix_skills_scope", "skills", ["scope"])
    op.create_table(
        "skill_versions",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("skill_id", UUID, sa.ForeignKey("skills.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE")),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("change_note", sa.Text(), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("feedback_ids", sa.JSON(), nullable=False),
        sa.Column("agent_run_id", UUID, sa.ForeignKey("agent_runs.id", ondelete="SET NULL")),
        sa.Column("created_by", sa.String(120), nullable=False),
        sa.Column("decided_by", sa.String(120)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_skill_versions_skill_id", "skill_versions", ["skill_id"])
    op.create_table(
        "agent_skills",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("scope", sa.String(40), nullable=False),
        sa.Column("agent_key", sa.String(80), nullable=False),
        sa.Column("skill_id", UUID, sa.ForeignKey("skills.id", ondelete="CASCADE"), nullable=False),
        sa.UniqueConstraint("scope", "agent_key", "skill_id", name="uq_agent_skills"),
    )
    op.create_index("ix_agent_skills_scope", "agent_skills", ["scope"])
    op.create_table(
        "skill_feedback",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("skill_id", UUID, sa.ForeignKey("skills.id", ondelete="CASCADE"), nullable=False),
        sa.Column("agent_key", sa.String(80), nullable=False),
        sa.Column("workflow_run_id", UUID, sa.ForeignKey("workflow_runs.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("used_in_version_id", UUID, sa.ForeignKey("skill_versions.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_skill_feedback_project_id", "skill_feedback", ["project_id"])
    op.create_index("ix_skill_feedback_skill_id", "skill_feedback", ["skill_id"])


def downgrade():
    for table in ("skill_feedback", "agent_skills", "skill_versions", "skills"):
        op.drop_table(table)
    for table in PROVENANCE_TABLES:
        op.drop_column(table, "source_agent_run_id")
    op.drop_column("agent_runs", "skills")
