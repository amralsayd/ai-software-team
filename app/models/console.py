import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ConsoleLine(Base):
    """One line of a run's console: what the platform did, and what an agent CLI or sandbox printed."""
    __tablename__ = "console_lines"
    __table_args__ = (Index("ix_console_lines_run", "workflow_run_id", "id"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    workflow_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="CASCADE"),
                                                       nullable=False)
    agent_key: Mapped[str | None] = mapped_column(String(80))
    stream: Mapped[str] = mapped_column(String(20), nullable=False)  # info|command|stdout|stderr|ok|warn|error
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
