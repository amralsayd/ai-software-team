"""Stack profiles: how to build and work with one technology (app/services/stack_profiles.py)."""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, JSON, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class StackProfile(Base):
    __tablename__ = "stack_profiles"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    key: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    product: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    rules: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    deliverable: Mapped[str] = mapped_column(String(40), nullable=False, default="other")  # app|website|service|script|library|other
    dockerfile: Mapped[str] = mapped_column(Text, nullable=False, default="")
    image: Mapped[str] = mapped_column(String(200), nullable=False, default="")  # the sandbox image once built
    writable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    memory_mb: Mapped[int] = mapped_column(Integer, nullable=False, default=2048)
    install_command: Mapped[list] = mapped_column(JSON, nullable=False, default=list)  # with network, before tests and builds
    test_command: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    create_commands: Mapped[list] = mapped_column(JSON, nullable=False, default=list)  # start the app (first version)
    hello_files: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)  # {path: text with {{name}} {{idea}} {{package}}}
    started_marker: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    build: Mapped[dict | None] = mapped_column(JSON)  # {label, command, artifacts, extension}
    run: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)  # how to run, for HOW-TO-RUN.md
    limits: Mapped[str] = mapped_column(Text, nullable=False, default="")  # what this environment cannot do (e.g. iOS builds)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft")  # draft|building|ready|failed
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="agent")  # builtin|agent|owner
    request: Mapped[str] = mapped_column(Text, nullable=False, default="")  # what was asked for
    log: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    created_by: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
                                                 nullable=False)
