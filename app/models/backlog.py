"""Backlog produced by the requirement-analysis agents, plus the knowledge links between items.

Hierarchy (foreign keys):
    Requirement -> Feature -> UserStory -> (AcceptanceCriterion, UxSpec, TestScenario, Task)
Cross-links (trace_links): concept mentions and requirement-to-requirement relations.
Every row carries project_id so data never mixes between projects.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _project_fk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


def _updated() -> Mapped[datetime]:
    """Set on every change made through the ORM (status, text, sprint, ...)."""
    return mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class Feature(Base):
    __tablename__ = "features"
    __table_args__ = (UniqueConstraint("project_id", "key", name="uq_features_project_key"),)
    id: Mapped[uuid.UUID] = _id()
    source_agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="SET NULL"))
    project_id: Mapped[uuid.UUID] = _project_fk()
    requirement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("requirements.id", ondelete="CASCADE"), nullable=False, index=True)
    workflow_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    key: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(250), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    business_value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    priority: Mapped[str] = mapped_column(String(20), nullable=False, default="should")
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="draft")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()
    stories: Mapped[list["UserStory"]] = relationship(back_populates="feature", cascade="all, delete-orphan",
                                                     order_by="UserStory.position")


class UserStory(Base):
    __tablename__ = "user_stories"
    __table_args__ = (UniqueConstraint("project_id", "key", name="uq_user_stories_project_key"),)
    id: Mapped[uuid.UUID] = _id()
    source_agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="SET NULL"))
    project_id: Mapped[uuid.UUID] = _project_fk()
    feature_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("features.id", ondelete="CASCADE"), nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(20), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    title: Mapped[str] = mapped_column(String(250), nullable=False)
    as_a: Mapped[str] = mapped_column(Text, nullable=False)
    i_want: Mapped[str] = mapped_column(Text, nullable=False)
    so_that: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(String(20), nullable=False, default="should")
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="draft")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()
    feature: Mapped[Feature] = relationship(back_populates="stories")
    criteria: Mapped[list["AcceptanceCriterion"]] = relationship(cascade="all, delete-orphan", order_by="AcceptanceCriterion.position")
    ux_spec: Mapped["UxSpec | None"] = relationship(cascade="all, delete-orphan", uselist=False)
    test_scenarios: Mapped[list["TestScenario"]] = relationship(cascade="all, delete-orphan", order_by="TestScenario.position")
    tasks: Mapped[list["Task"]] = relationship(back_populates="story", cascade="all, delete-orphan", order_by="Task.position")


class AcceptanceCriterion(Base):
    """kind: functional (product owner), business (rule), edge (edge case), ux (UX designer)."""
    __tablename__ = "acceptance_criteria"
    id: Mapped[uuid.UUID] = _id()
    source_agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="SET NULL"))
    project_id: Mapped[uuid.UUID] = _project_fk()
    story_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("user_stories.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    source_agent: Mapped[str] = mapped_column(String(80), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class UxSpec(Base):
    __tablename__ = "ux_specs"
    id: Mapped[uuid.UUID] = _id()
    source_agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="SET NULL"))
    project_id: Mapped[uuid.UUID] = _project_fk()
    story_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("user_stories.id", ondelete="CASCADE"), nullable=False, unique=True)
    user_flow: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    screens: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    states: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    accessibility: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    microcopy: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    usability_risks: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="current", server_default="current")  # current|needs_review
    history: Mapped[list] = mapped_column(JSON, nullable=False, default=list, server_default="[]")  # earlier versions


class TestScenario(Base):
    __tablename__ = "test_scenarios"
    __test__ = False  # not a pytest test class
    id: Mapped[uuid.UUID] = _id()
    source_agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="SET NULL"))
    project_id: Mapped[uuid.UUID] = _project_fk()
    story_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("user_stories.id", ondelete="CASCADE"), nullable=False, index=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    title: Mapped[str] = mapped_column(String(250), nullable=False)
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    steps: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    expected_result: Mapped[str] = mapped_column(Text, nullable=False)


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (UniqueConstraint("project_id", "key", name="uq_tasks_project_key"),)
    id: Mapped[uuid.UUID] = _id()
    source_agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="SET NULL"))
    project_id: Mapped[uuid.UUID] = _project_fk()
    story_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("user_stories.id", ondelete="CASCADE"), nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(20), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    title: Mapped[str] = mapped_column(String(250), nullable=False)
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    acceptance_criteria: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    estimate_points: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="draft")
    sprint_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("sprints.id", ondelete="SET NULL"), index=True)
    assignee: Mapped[str | None] = mapped_column(String(120))  # an agent key (e.g. backend_developer) or a person
    previous_status: Mapped[str | None] = mapped_column(String(30))  # where a blocked task returns to
    status_reason: Mapped[str | None] = mapped_column(Text)
    needs_graphics: Mapped[bool] = mapped_column(nullable=False, default=False, server_default="false")  # Scrum Master
    # what the task produced, recorded for the tasks that depend on it: {"designs": [...], "development": {...}}
    outputs: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, server_default="{}")
    # attachments of other tasks linked by the owner as input: [{"design_asset_id", "note", "added_by", "added_at"}]
    inputs: Mapped[list] = mapped_column(JSON, nullable=False, default=list, server_default="[]")
    # who implements it, chosen by the owner: {"agent": "backend_developer", "provider", "model", "effort"} (all optional)
    agent_choice: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, server_default="{}")
    part: Mapped[str | None] = mapped_column(String(60))  # the sub-project it works in (None: the first one)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()
    story: Mapped[UserStory] = relationship(back_populates="tasks")


class TaskDependency(Base):
    __tablename__ = "task_dependencies"
    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    depends_on_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)


class Concept(Base):
    """Domain glossary term shared across requirements of one project."""
    __tablename__ = "concepts"
    __table_args__ = (UniqueConstraint("project_id", "normalized_name", name="uq_concepts_project_name"),)
    id: Mapped[uuid.UUID] = _id()
    project_id: Mapped[uuid.UUID] = _project_fk()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(120), nullable=False)
    definition: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = _created()


class TraceLink(Base):
    """Typed edge between two backlog items (or a concept and an item).

    relation: mentions | depends_on | conflicts_with | refines | duplicates | related_to
    """
    __tablename__ = "trace_links"
    __table_args__ = (UniqueConstraint("source_type", "source_id", "target_type", "target_id", "relation",
                                       name="uq_trace_links_edge"),)
    id: Mapped[uuid.UUID] = _id()
    project_id: Mapped[uuid.UUID] = _project_fk()
    source_type: Mapped[str] = mapped_column(String(30), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    target_type: Mapped[str] = mapped_column(String(30), nullable=False)
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    relation: Mapped[str] = mapped_column(String(30), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_by: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = _created()


class Report(Base):
    """Markdown report produced for a subject (requirement, task, project)."""
    __tablename__ = "reports"
    id: Mapped[uuid.UUID] = _id()
    project_id: Mapped[uuid.UUID] = _project_fk()
    workflow_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(30), nullable=False)
    subject_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(250), nullable=False)
    content_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _created()


class Sprint(Base):
    """status: planning | proposed | approved | active | completed | cancelled"""
    __tablename__ = "sprints"
    __table_args__ = (UniqueConstraint("project_id", "key", name="uq_sprints_project_key"),)
    id: Mapped[uuid.UUID] = _id()
    project_id: Mapped[uuid.UUID] = _project_fk()
    key: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="planning")
    capacity_points: Mapped[int] = mapped_column(Integer, nullable=False)
    length_days: Mapped[int] = mapped_column(Integer, nullable=False)
    start_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    workflow_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    # models for every agent working on its tasks (a ModelSelection: default and per agent), chosen when it runs
    models: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, server_default="{}")
    created_at: Mapped[datetime] = _created()


class TaskEvent(Base):
    """Every status change of a task: who moved it, from where to where, why, with what evidence."""
    __tablename__ = "task_events"
    id: Mapped[uuid.UUID] = _id()
    project_id: Mapped[uuid.UUID] = _project_fk()
    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    from_status: Mapped[str] = mapped_column(String(30), nullable=False)
    to_status: Mapped[str] = mapped_column(String(30), nullable=False)
    actor: Mapped[str] = mapped_column(String(120), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    evidence: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created()


class TaskExecution(Base):
    """One run of a developer agent on a task: its worktree, change, tests and commit."""
    __tablename__ = "task_executions"
    id: Mapped[uuid.UUID] = _id()
    project_id: Mapped[uuid.UUID] = _project_fk()
    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    workflow_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    agent_key: Mapped[str] = mapped_column(String(60), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")  # queued|running|succeeded|failed
    backend: Mapped[str] = mapped_column(String(20), nullable=False)  # process|docker
    branch: Mapped[str] = mapped_column(String(120), nullable=False)
    base_commit: Mapped[str | None] = mapped_column(String(64))
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    changed_files: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    diff: Mapped[str] = mapped_column(Text, nullable=False, default="")
    test_command: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    test_output: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tests_passed: Mapped[bool | None] = mapped_column()
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    command_log: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    known_issues: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # notes for the project knowledge ({section, text}); added to it when the task is done
    knowledge: Mapped[list] = mapped_column(JSON, nullable=False, default=list, server_default="[]")
    error: Mapped[str | None] = mapped_column(Text)
    started_by: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = _created()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TaskReview(Base):
    """A code or security review of a developer agent's change."""
    __tablename__ = "task_reviews"
    id: Mapped[uuid.UUID] = _id()
    project_id: Mapped[uuid.UUID] = _project_fk()
    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    execution_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("task_executions.id", ondelete="SET NULL"))
    workflow_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    agent_key: Mapped[str] = mapped_column(String(60), nullable=False)  # code_reviewer | security_reviewer
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="running")  # running|approved|changes_requested|failed
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    findings: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    evidence: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, server_default="{}")  # UX: checks, screenshots
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class TestRun(Base):
    """The Tester's independent tests for a task, run in the sandbox."""
    __tablename__ = "test_runs"
    __test__ = False
    id: Mapped[uuid.UUID] = _id()
    project_id: Mapped[uuid.UUID] = _project_fk()
    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    execution_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("task_executions.id", ondelete="SET NULL"))
    workflow_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")  # queued|running|passed|failed|error
    retest: Mapped[bool] = mapped_column(nullable=False, default=False)  # re-ran tests written earlier
    test_files: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    test_command: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    cases: Mapped[list] = mapped_column(JSON, nullable=False, default=list)  # [{name, scenario, severity, expected}]
    output: Mapped[str] = mapped_column(Text, nullable=False, default="")
    exit_code: Mapped[int | None] = mapped_column(Integer)
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Bug(Base):
    """A defect found by the Tester: B-n, with steps, expected and actual results."""
    __tablename__ = "bugs"
    __table_args__ = (UniqueConstraint("project_id", "key"),)
    id: Mapped[uuid.UUID] = _id()
    project_id: Mapped[uuid.UUID] = _project_fk()
    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    test_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("test_runs.id", ondelete="SET NULL"))
    key: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)  # critical|high|medium|low
    steps: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    expected: Mapped[str] = mapped_column(Text, nullable=False, default="")
    actual: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="open")  # open|fixed|closed
    verified_by_test_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("test_runs.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created()


class Release(Base):
    """A sprint's done work on its way to the base branch: checks, approval, push, pull request, CI, merge."""
    __tablename__ = "releases"
    id: Mapped[uuid.UUID] = _id()
    project_id: Mapped[uuid.UUID] = _project_fk()
    sprint_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sprints.id", ondelete="CASCADE"), nullable=False, index=True)
    workflow_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    # preparing | checks_failed | awaiting_approval | rejected | publishing | checks_pending | ci_failed |
    # awaiting_merge | merging | merged | merge_rejected | failed
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="preparing")
    mode: Mapped[str] = mapped_column(String(20), nullable=False)  # simulation | github
    repository: Mapped[str | None] = mapped_column(String(200))  # owner/name on GitHub
    credential_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("repository_credentials.id", ondelete="SET NULL"))
    base_branch: Mapped[str | None] = mapped_column(String(200))
    head_branch: Mapped[str] = mapped_column(String(200), nullable=False)
    head_sha: Mapped[str | None] = mapped_column(String(64))
    merge_sha: Mapped[str | None] = mapped_column(String(64))
    create_issues: Mapped[bool] = mapped_column(nullable=False, default=False)
    issues: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    pr_number: Mapped[int | None] = mapped_column(Integer)
    pr_url: Mapped[str | None] = mapped_column(Text)
    task_keys: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    devops: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    local_checks: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    secret_findings: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    ci_checks: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    notes_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class RequirementChange(Base):
    """An edit of an analysed requirement and its UX impact: affected stories, related items, tasks to revisit."""
    __tablename__ = "requirement_changes"
    id: Mapped[uuid.UUID] = _id()
    project_id: Mapped[uuid.UUID] = _project_fk()
    requirement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("requirements.id", ondelete="CASCADE"), nullable=False, index=True)
    workflow_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="open")  # open|reanalyzing|proposed|applied|dismissed|failed
    before: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    after: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    impact: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    proposal: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    applied: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = _created()


class ProjectVersion(Base):
    """A version of the project: the previous version plus the chosen done tasks, tagged vN in the repository and
    copied to the project folder (releases/vN)."""
    __tablename__ = "project_versions"
    __table_args__ = (UniqueConstraint("project_id", "number", name="uq_project_versions_number"),)
    id: Mapped[uuid.UUID] = _id()
    project_id: Mapped[uuid.UUID] = _project_fk()
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="building")  # building | ready | failed
    base_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("project_versions.id", ondelete="SET NULL"))
    task_keys: Mapped[list] = mapped_column(JSON, nullable=False, default=list, server_default="[]")
    chosen: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, server_default="{}")
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    log: Mapped[list] = mapped_column(JSON, nullable=False, default=list, server_default="[]")
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    tag: Mapped[str | None] = mapped_column(String(80))
    snapshot_path: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = _created()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectKnowledge(Base):
    """One line of the project's shared knowledge (app/services/project_knowledge.py)."""
    __tablename__ = "project_knowledge"
    id: Mapped[uuid.UUID] = _id()
    project_id: Mapped[uuid.UUID] = _project_fk()
    section: Mapped[str] = mapped_column(String(30), nullable=False)  # architecture|database|standards|decisions|pitfalls|contracts
    part: Mapped[str | None] = mapped_column(String(40))  # the sub-project it is about; None: the whole project
    text: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(60), nullable=False)  # an agent key, owner, or seed
    task_key: Mapped[str | None] = mapped_column(String(20))
    created_by: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()
