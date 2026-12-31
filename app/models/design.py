import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class DesignAsset(Base):
    """One variant the Graphic Designer made for a task (a logo, icon, illustration or animation), in SVG and the
    rendered PNG / animated GIF. proposed -> selected (by the owner) | not_selected."""
    __tablename__ = "design_assets"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"),
                                                  nullable=False, index=True)
    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"),
                                               nullable=False, index=True)
    workflow_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="CASCADE"),
                                                       nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(40), nullable=False, default="graphic_designer")  # the design agent
    variant: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    concept: Mapped[str] = mapped_column(Text, nullable=False, default="")
    palette: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    files: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)  # format -> path under the workspace
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="proposed")
    decided_by: Mapped[str | None] = mapped_column(String(120))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
