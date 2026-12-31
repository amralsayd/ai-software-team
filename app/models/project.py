import uuid
from datetime import datetime
from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func, JSON
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.db.base import Base

class Project(Base):
    __tablename__ = "projects"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # English name; its slug is the machine name used for folders (assigned automatically, unique)
    name_en: Mapped[str] = mapped_column(String(200), nullable=False, default="", server_default="")
    machine_name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="active")
    source_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    repository_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    repository_branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    workspace_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    import_status: Mapped[str] = mapped_column(String(30), nullable=False, default="not_imported")
    source_metadata: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    import_stage: Mapped[str | None] = mapped_column(String(30), nullable=True)
    import_progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    import_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    credential_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("repository_credentials.id", ondelete="SET NULL"), nullable=True)
    # The project brief: problem, users, goals, examples, constraints, success metrics (see ProjectBrief).
    brief: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, server_default="{}")
    # Benchmark, competitor, inspiration and reference links (see ProjectLink).
    links: Mapped[list] = mapped_column(JSON, nullable=False, default=list, server_default="[]")
    # Features and requirements the owner added from the Idea page: {id, title, description, priority, target,
    # requirement (key once it exists), added_by, added_at}
    additions: Mapped[list] = mapped_column(JSON, nullable=False, default=list, server_default="[]")
    # Idea analysis gate: not_started | analyzing | awaiting_approval | approved | rejected | skipped
    inception_status: Mapped[str] = mapped_column(String(30), nullable=False, default="not_started",
                                                  server_default="skipped")
    # Language the agents write in for this project: en | ar
    language: Mapped[str] = mapped_column(String(5), nullable=False, default="en", server_default="en")
    # {"quality": "full" | "light" | "functional" | "off", "skip": [agent keys]} for requirement analyses
    analysis_options: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, server_default="{}")
    # {"mode": "isolated" | "direct", "parts": [{"name", "folder", "description"}], "run": {part: {...}}}: see code_parts
    code_settings: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    requirements: Mapped[list["Requirement"]] = relationship(back_populates="project", cascade="all, delete-orphan")

class Requirement(Base):
    __tablename__ = "requirements"
    __table_args__ = (UniqueConstraint("project_id", "key", name="uq_requirements_project_key"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(250), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    analysis_status: Mapped[str] = mapped_column(String(30), nullable=False, default="not_analyzed",
                                                 server_default="not_analyzed")
    source: Mapped[str] = mapped_column(String(30), nullable=False, default="user")
    priority: Mapped[str] = mapped_column(String(20), nullable=False, default="medium")
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="submitted")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    project: Mapped[Project] = relationship(back_populates="requirements")


class ProjectAsset(Base):
    """An image attached to the project brief (mockups, screenshots, sketches, benchmark captures)."""
    __tablename__ = "project_assets"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="image")
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    media_type: Mapped[str] = mapped_column(String(60), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    caption: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def _slug(text: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:70]


from sqlalchemy import event, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402


@event.listens_for(Session, "before_flush")
def _assign_machine_names(session, flush_context, instances):
    """New projects, and projects whose English name changed, get a unique machine name from the English name
    (or the name when it is in English; otherwise project-<id8>)."""
    for obj in list(session.new) + list(session.dirty):
        if not isinstance(obj, Project):
            continue
        from sqlalchemy import inspect as sa_inspect
        changed = obj in session.new or sa_inspect(obj).attrs.name_en.history.has_changes()
        if not changed and obj.machine_name:
            continue
        if obj.id is None:
            obj.id = uuid.uuid4()
        english = obj.name_en or (obj.name if obj.name.isascii() else "")
        base = _slug(english) or f"project-{str(obj.id)[:8]}"
        slug, n = base, 2
        with session.no_autoflush:
            while session.scalar(select(Project.id).where(Project.machine_name == slug, Project.id != obj.id)):
                slug, n = f"{base}-{n}", n + 1
        obj.machine_name = slug
