"""Agent run attempts (full history) and generated deliverables."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0006_history_deliverables"
down_revision = "0005_backlog_knowledge"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.create_table(
        "agent_run_attempts",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("agent_run_id", UUID, sa.ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("effort", sa.String(20)),
        sa.Column("system_prompt", sa.Text(), nullable=False),
        sa.Column("user_message", sa.Text(), nullable=False),
        sa.Column("raw_output", sa.Text()),
        sa.Column("parsed_output", sa.JSON()),
        sa.Column("problems", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("duration_ms", sa.Integer()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_agent_run_attempts_agent_run_id", "agent_run_attempts", ["agent_run_id"])
    op.create_table(
        "deliverables",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("requirement_id", UUID, sa.ForeignKey("requirements.id", ondelete="CASCADE"), nullable=False),
        sa.Column("analysis_run_id", UUID, sa.ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("job_run_id", UUID, sa.ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("type", sa.String(40), nullable=False),
        sa.Column("title", sa.String(250), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("files", sa.JSON(), nullable=False),
        sa.Column("notes", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("created_by", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_deliverables_project_id", "deliverables", ["project_id"])
    op.create_index("ix_deliverables_requirement_id", "deliverables", ["requirement_id"])
    op.create_index("ix_deliverables_job_run_id", "deliverables", ["job_run_id"])


def downgrade():
    op.drop_table("deliverables")
    op.drop_table("agent_run_attempts")
