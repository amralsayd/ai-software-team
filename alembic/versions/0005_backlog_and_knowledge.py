"""Backlog (features, stories, criteria, UX specs, test scenarios, tasks), concepts, trace links, reports."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0005_backlog_knowledge"
down_revision = "0004_credentials_import_jobs"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def _project_fk():
    return sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)


def _created():
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade():
    # requirements: stable per-project key (R-1, R-2, ...) and analysis status
    op.add_column("requirements", sa.Column("key", sa.String(20), nullable=True))
    op.add_column("requirements", sa.Column("analysis_status", sa.String(30), nullable=False, server_default="not_analyzed"))
    op.execute("""
        UPDATE requirements r SET key = 'R-' || numbered.n
        FROM (SELECT id, row_number() OVER (PARTITION BY project_id ORDER BY created_at, id) AS n FROM requirements) numbered
        WHERE r.id = numbered.id
    """)
    op.alter_column("requirements", "key", nullable=False)
    op.create_unique_constraint("uq_requirements_project_key", "requirements", ["project_id", "key"])

    # agent_runs: link to workflow run and usage
    op.add_column("agent_runs", sa.Column("workflow_run_id", UUID, sa.ForeignKey("workflow_runs.id", ondelete="CASCADE")))
    op.create_index("ix_agent_runs_workflow_run_id", "agent_runs", ["workflow_run_id"])
    op.add_column("agent_runs", sa.Column("prompt_version", sa.String(40)))
    op.add_column("agent_runs", sa.Column("input_tokens", sa.Integer()))
    op.add_column("agent_runs", sa.Column("output_tokens", sa.Integer()))
    op.add_column("agent_runs", sa.Column("attempts", sa.Integer(), nullable=False, server_default="1"))

    op.create_table(
        "features",
        sa.Column("id", UUID, primary_key=True), _project_fk(),
        sa.Column("requirement_id", UUID, sa.ForeignKey("requirements.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workflow_run_id", UUID, sa.ForeignKey("workflow_runs.id", ondelete="SET NULL")),
        sa.Column("key", sa.String(20), nullable=False),
        sa.Column("title", sa.String(250), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("business_value", sa.Text(), nullable=False),
        sa.Column("priority", sa.String(20), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        _created(),
        sa.UniqueConstraint("project_id", "key", name="uq_features_project_key"),
    )
    op.create_index("ix_features_project_id", "features", ["project_id"])
    op.create_index("ix_features_requirement_id", "features", ["requirement_id"])

    op.create_table(
        "user_stories",
        sa.Column("id", UUID, primary_key=True), _project_fk(),
        sa.Column("feature_id", UUID, sa.ForeignKey("features.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key", sa.String(20), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(250), nullable=False),
        sa.Column("as_a", sa.Text(), nullable=False),
        sa.Column("i_want", sa.Text(), nullable=False),
        sa.Column("so_that", sa.Text(), nullable=False),
        sa.Column("priority", sa.String(20), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        _created(),
        sa.UniqueConstraint("project_id", "key", name="uq_user_stories_project_key"),
    )
    op.create_index("ix_user_stories_project_id", "user_stories", ["project_id"])
    op.create_index("ix_user_stories_feature_id", "user_stories", ["feature_id"])

    op.create_table(
        "acceptance_criteria",
        sa.Column("id", UUID, primary_key=True), _project_fk(),
        sa.Column("story_id", UUID, sa.ForeignKey("user_stories.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("source_agent", sa.String(80), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    op.create_index("ix_acceptance_criteria_project_id", "acceptance_criteria", ["project_id"])
    op.create_index("ix_acceptance_criteria_story_id", "acceptance_criteria", ["story_id"])

    op.create_table(
        "ux_specs",
        sa.Column("id", UUID, primary_key=True), _project_fk(),
        sa.Column("story_id", UUID, sa.ForeignKey("user_stories.id", ondelete="CASCADE"), nullable=False, unique=True),
        *[sa.Column(name, sa.JSON(), nullable=False)
          for name in ("user_flow", "screens", "states", "accessibility", "microcopy", "usability_risks")],
    )
    op.create_index("ix_ux_specs_project_id", "ux_specs", ["project_id"])

    op.create_table(
        "test_scenarios",
        sa.Column("id", UUID, primary_key=True), _project_fk(),
        sa.Column("story_id", UUID, sa.ForeignKey("user_stories.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(250), nullable=False),
        sa.Column("type", sa.String(20), nullable=False),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.Column("expected_result", sa.Text(), nullable=False),
    )
    op.create_index("ix_test_scenarios_project_id", "test_scenarios", ["project_id"])
    op.create_index("ix_test_scenarios_story_id", "test_scenarios", ["story_id"])

    op.create_table(
        "tasks",
        sa.Column("id", UUID, primary_key=True), _project_fk(),
        sa.Column("story_id", UUID, sa.ForeignKey("user_stories.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key", sa.String(20), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(250), nullable=False),
        sa.Column("type", sa.String(20), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("acceptance_criteria", sa.JSON(), nullable=False),
        sa.Column("estimate_points", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        _created(),
        sa.UniqueConstraint("project_id", "key", name="uq_tasks_project_key"),
    )
    op.create_index("ix_tasks_project_id", "tasks", ["project_id"])
    op.create_index("ix_tasks_story_id", "tasks", ["story_id"])

    op.create_table(
        "task_dependencies",
        sa.Column("task_id", UUID, sa.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("depends_on_id", UUID, sa.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
    )

    op.create_table(
        "concepts",
        sa.Column("id", UUID, primary_key=True), _project_fk(),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("normalized_name", sa.String(120), nullable=False),
        sa.Column("definition", sa.Text(), nullable=False),
        _created(),
        sa.UniqueConstraint("project_id", "normalized_name", name="uq_concepts_project_name"),
    )
    op.create_index("ix_concepts_project_id", "concepts", ["project_id"])

    op.create_table(
        "trace_links",
        sa.Column("id", UUID, primary_key=True), _project_fk(),
        sa.Column("source_type", sa.String(30), nullable=False),
        sa.Column("source_id", UUID, nullable=False),
        sa.Column("target_type", sa.String(30), nullable=False),
        sa.Column("target_id", UUID, nullable=False),
        sa.Column("relation", sa.String(30), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("created_by", sa.String(80), nullable=False),
        _created(),
        sa.UniqueConstraint("source_type", "source_id", "target_type", "target_id", "relation", name="uq_trace_links_edge"),
    )
    op.create_index("ix_trace_links_project_id", "trace_links", ["project_id"])
    op.create_index("ix_trace_links_source_id", "trace_links", ["source_id"])
    op.create_index("ix_trace_links_target_id", "trace_links", ["target_id"])

    op.create_table(
        "reports",
        sa.Column("id", UUID, primary_key=True), _project_fk(),
        sa.Column("workflow_run_id", UUID, sa.ForeignKey("workflow_runs.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("subject_type", sa.String(30), nullable=False),
        sa.Column("subject_id", UUID, nullable=False),
        sa.Column("title", sa.String(250), nullable=False),
        sa.Column("content_markdown", sa.Text(), nullable=False),
        _created(),
    )
    op.create_index("ix_reports_project_id", "reports", ["project_id"])
    op.create_index("ix_reports_subject_id", "reports", ["subject_id"])


def downgrade():
    for table in ("reports", "trace_links", "concepts", "task_dependencies", "tasks", "test_scenarios",
                  "ux_specs", "acceptance_criteria", "user_stories", "features"):
        op.drop_table(table)
    op.drop_index("ix_agent_runs_workflow_run_id", table_name="agent_runs")
    for column in ("attempts", "output_tokens", "input_tokens", "prompt_version", "workflow_run_id"):
        op.drop_column("agent_runs", column)
    op.drop_constraint("uq_requirements_project_key", "requirements", type_="unique")
    op.drop_column("requirements", "analysis_status")
    op.drop_column("requirements", "key")
