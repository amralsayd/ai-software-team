import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class DeliveryPlan(Base):
    """A version of the project's delivery plan: proposed by the agents, then approved (one approved plan at a time)."""
    __tablename__ = "delivery_plans"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"),
                                                  nullable=False, index=True)
    workflow_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True),
                                                              ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    # planning | proposed | approved | changes_requested | rejected | superseded | failed
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    risks: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    deferred: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    insights: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)  # the Requirements Learner's output
    sprint_capacity: Mapped[int | None] = mapped_column(Integer)  # points per suggested sprint
    created_by: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeliveryPhase(Base):
    """One phase of a plan: several requirements delivered together. planned -> active -> done."""
    __tablename__ = "delivery_phases"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    plan_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("delivery_plans.id", ondelete="CASCADE"),
                                               nullable=False, index=True)
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"),
                                                  nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(20), nullable=False)  # PH-n, numbered across the project's plans
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False, default="")
    rationale: Mapped[str] = mapped_column(Text, nullable=False, default="")
    exit_criteria: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    requirement_keys: Mapped[list] = mapped_column(JSON, nullable=False, default=list)  # the epics' requirements
    epic_keys: Mapped[list] = mapped_column(JSON, nullable=False, default=list)  # backlog epics (features F-n)
    # [{"name", "goal", "task_keys", "points", "rationale"}]: the planner's suggested sprints, in order
    sprint_suggestions: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="planned")
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
