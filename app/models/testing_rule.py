"""Testing rules: what tests must and must not do, by technology, topic and priority (app/services/testing_rules.py)."""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, JSON, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TestingRule(Base):
    __tablename__ = "testing_rules"
    __test__ = False
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # None: a platform rule (every project); else the project's own rule or its override of a platform rule
    project_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"),
                                                         index=True)
    key: Mapped[str | None] = mapped_column(String(80))  # a platform rule's stable name, e.g. flutter.fake-clock
    overrides_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("testing_rules.id",
                                                                                          ondelete="CASCADE"))
    technology: Mapped[str] = mapped_column(String(40), nullable=False)  # general | flutter | sql | web | laravel ...
    category: Mapped[str] = mapped_column(String(80), nullable=False, default="")  # e.g. widget tests, database
    tier: Mapped[str] = mapped_column(String(20), nullable=False, default="basic")
    text: Mapped[str] = mapped_column(Text, nullable=False)
    roles: Mapped[list] = mapped_column(JSON, nullable=False, default=list)  # developer, tester, qa (empty: all)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")  # active | disabled | proposed
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="platform")  # platform | learned | owner
    evidence: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)  # why it exists (tasks, failures)
    created_by: Mapped[str] = mapped_column(String(120), nullable=False, default="platform")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
