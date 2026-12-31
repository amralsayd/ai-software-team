from collections import defaultdict
import re
import shutil
import uuid
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.models.agent import AgentRun
from app.models.audit import AuditLog
from app.models.credential import RepositoryCredential
from app.models.project import Project, Requirement
from app.models.workflow import WorkflowRun
from app.schemas.project import (
    AuditLogRead, ImportStatusRead, ProjectContextRead, ProjectCreate, ProjectImportResult, ProjectRead,
    ProjectSummary, ProjectUpdate, RepositoryImportRequest, RetryImportRequest, RequirementCreate, RequirementRead,
)
from app.core.access import accessible_project_ids
from app.services import members as member_service
from app.services import imports
from app.services import skills as skill_service
from app.services import workspace as ws
from app.services.audit import record_audit, snapshot

router = APIRouter()

PROJECT_AUDIT_FIELDS = ("name", "name_en", "machine_name", "description", "status", "source_type", "repository_url",
                        "repository_branch", "import_status", "inception_status", "brief", "links")
BRANCH_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,254}")
UPLOAD_CHUNK_BYTES = 1024 * 1024


def get_project_or_404(project_id: uuid.UUID, db: Session) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def ensure_writable(project: Project) -> None:
    if project.status == "archived":
        raise HTTPException(status_code=409, detail="Project is archived. Restore it before making changes")


def ensure_not_importing(project: Project) -> None:
    if project.import_status in ("queued", "importing"):
        raise HTTPException(status_code=409, detail="An import is already in progress for this project")


def _queue(db: Session, project: Project, actor: str, action: str) -> None:
    project.import_status = "queued"
    project.import_stage = "queued"
    project.import_progress = 0
    project.import_error = None
    record_audit(db, actor=actor, action=action, entity_type="project", entity_id=project.id,
                 project_id=project.id, after=snapshot(project, PROJECT_AUDIT_FIELDS))
    db.commit()
    db.refresh(project)


def _save_upload(file: UploadFile) -> Path:
    """Stream the upload to disk, enforcing the size limit without holding it in memory."""
    max_bytes = settings.import_max_archive_mb * 1024 * 1024
    target = ws.uploads_dir() / f"{uuid.uuid4()}.zip"
    written = 0
    try:
        with target.open("wb") as output:
            while chunk := file.file.read(UPLOAD_CHUNK_BYTES):
                written += len(chunk)
                if written > max_bytes:
                    raise HTTPException(status_code=413,
                                        detail=f"ZIP archive exceeds {settings.import_max_archive_mb} MB")
                output.write(chunk)
        if not zipfile.is_zipfile(target):
            raise HTTPException(status_code=400, detail="Uploaded file is not a valid ZIP archive")
        return target
    except Exception:
        target.unlink(missing_ok=True)
        raise


def _check_credential(db: Session, credential_id: uuid.UUID, repository_url: str) -> None:
    credential = db.get(RepositoryCredential, credential_id)
    if credential is None:
        raise HTTPException(status_code=422, detail="Credential not found")
    if credential.host != urlparse(repository_url).hostname:
        raise HTTPException(status_code=422, detail=f"Credential is for {credential.host}, not this repository host")


@router.post("", response_model=ProjectRead, status_code=status.HTTP_201_CREATED)
def create_project(payload: ProjectCreate, db: Session = Depends(get_db),
                   user: CurrentUser = Depends(get_current_user)):
    project = Project(name=payload.name, name_en=payload.name_en.strip(), description=payload.description, brief=payload.brief.model_dump(),
                      links=[link.model_dump() for link in payload.links],
                      inception_status="skipped" if payload.skip_inception else "not_started",
                      language=payload.language, analysis_options=payload.analysis_options.model_dump())
    db.add(project)
    db.flush()
    skill_service.ensure_project_skills(db, project.id)  # built on the skills catalog from the start
    member_service.add_owner(db, project.id, user)  # whoever creates a project owns it
    record_audit(db, actor=user.username, action="project.created", entity_type="project", entity_id=project.id,
                 project_id=project.id, after=snapshot(project, PROJECT_AUDIT_FIELDS))
    db.commit()
    db.refresh(project)
    return project


@router.get("", response_model=list[ProjectRead])
def list_projects(
    status_filter: str | None = Query(default=None, alias="status", pattern="^(active|paused|archived)$"),
    search: str | None = Query(default=None, min_length=1, max_length=200),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    statement = select(Project)
    visible = accessible_project_ids(db, user)
    if visible is not None:
        statement = statement.where(Project.id.in_(visible))
    if status_filter:
        statement = statement.where(Project.status == status_filter)
    if search:
        statement = statement.where(Project.name.ilike(f"%{search}%"))
    return db.scalars(statement.order_by(Project.created_at.desc())).all()


@router.post("/import/repository", response_model=ProjectRead, status_code=status.HTTP_202_ACCEPTED)
def import_repository(payload: RepositoryImportRequest, db: Session = Depends(get_db),
                      user: CurrentUser = Depends(get_current_user)):
    """Queue a Git import. Poll `GET /projects/{id}/import-status` for progress."""
    repository_url = ws.validate_repository_url(payload.repository_url)
    if payload.branch and not BRANCH_PATTERN.fullmatch(payload.branch):
        raise HTTPException(status_code=422, detail="Invalid branch name")
    if payload.credential_id is not None:
        _check_credential(db, payload.credential_id, repository_url)
    repository_name = Path(urlparse(repository_url).path).name.removesuffix(".git")
    project = Project(name=payload.name or repository_name.replace("-", " ").replace("_", " ").title(),
                      description=payload.description, source_type="git", repository_url=repository_url,
                      repository_branch=payload.branch, credential_id=payload.credential_id,
                      inception_status="skipped")  # an existing codebase; the idea stage can still be run
    db.add(project)
    db.flush()
    skill_service.ensure_project_skills(db, project.id)
    member_service.add_owner(db, project.id, user)
    _queue(db, project, user.username, "project.import_queued")
    imports.submit(imports.run_git_import, project.id, user.username)
    return project


@router.post("/import/archive", response_model=ProjectRead, status_code=status.HTTP_202_ACCEPTED)
def import_archive(
    file: UploadFile = File(...),
    name: str = Form(..., min_length=2, max_length=200),
    description: str | None = Form(default=None),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    """Upload a ZIP and queue extraction. Poll `GET /projects/{id}/import-status` for progress."""
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=415, detail="Upload a ZIP archive")
    archive_path = _save_upload(file)
    project = Project(name=name, description=description, source_type="archive", inception_status="skipped")
    db.add(project)
    db.flush()
    skill_service.ensure_project_skills(db, project.id)
    member_service.add_owner(db, project.id, user)
    _queue(db, project, user.username, "project.import_queued")
    imports.submit(imports.run_archive_import, project.id, archive_path, user.username)
    return project


@router.get("/{project_id}/import-status", response_model=ImportStatusRead)
def get_import_status(project_id: uuid.UUID, db: Session = Depends(get_db)):
    project = get_project_or_404(project_id, db)
    metadata = project.source_metadata or {}
    return ImportStatusRead(project_id=project.id, import_status=project.import_status,
                            import_stage=project.import_stage, import_progress=project.import_progress,
                            import_error=project.import_error, file_count=metadata.get("file_count"),
                            detected_languages=metadata.get("detected_languages", []),
                            excluded_secret_files=metadata.get("excluded_secret_files", []))


@router.post("/{project_id}/import/retry", response_model=ProjectRead, status_code=status.HTTP_202_ACCEPTED)
def retry_import(project_id: uuid.UUID, payload: RetryImportRequest | None = None, db: Session = Depends(get_db),
                 user: CurrentUser = Depends(get_current_user)):
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    if project.import_status != "failed":
        raise HTTPException(status_code=409, detail="Only failed imports can be retried")
    if project.source_type != "git":
        raise HTTPException(status_code=409, detail="ZIP imports cannot be retried; upload the archive again")
    if payload and payload.credential_id is not None:
        _check_credential(db, payload.credential_id, project.repository_url)
        project.credential_id = payload.credential_id
    _queue(db, project, user.username, "project.import_retried")
    imports.submit(imports.run_git_import, project.id, user.username)
    return project


@router.get("/{project_id}", response_model=ProjectRead)
def get_project(project_id: uuid.UUID, db: Session = Depends(get_db)):
    return get_project_or_404(project_id, db)


@router.patch("/{project_id}", response_model=ProjectRead)
def update_project(project_id: uuid.UUID, payload: ProjectUpdate, db: Session = Depends(get_db),
                   user: CurrentUser = Depends(get_current_user)):
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    changes = payload.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] is None:
        raise HTTPException(status_code=422, detail="Project name cannot be null")
    if "status" in changes and changes["status"] is None:
        raise HTTPException(status_code=422, detail="Project status cannot be null")
    before = snapshot(project, PROJECT_AUDIT_FIELDS)
    for field, value in changes.items():
        setattr(project, field, value)
    if changes:
        record_audit(db, actor=user.username, action="project.updated", entity_type="project",
                     entity_id=project.id, project_id=project.id, before=before,
                     after=snapshot(project, PROJECT_AUDIT_FIELDS))
        db.commit()
        db.refresh(project)
    return project


@router.post("/{project_id}/archive", response_model=ProjectRead)
def archive_project(project_id: uuid.UUID, db: Session = Depends(get_db),
                    user: CurrentUser = Depends(get_current_user)):
    project = get_project_or_404(project_id, db)
    if project.status != "archived":
        before = snapshot(project, ("status",))
        project.status = "archived"
        record_audit(db, actor=user.username, action="project.archived",
                     entity_type="project", entity_id=project.id, project_id=project.id,
                     before=before, after={"status": "archived"})
        db.commit()
    db.refresh(project)
    return project


@router.post("/{project_id}/restore", response_model=ProjectRead)
def restore_project(project_id: uuid.UUID, db: Session = Depends(get_db),
                    user: CurrentUser = Depends(get_current_user)):
    project = get_project_or_404(project_id, db)
    if project.status != "active":
        before = snapshot(project, ("status",))
        project.status = "active"
        record_audit(db, actor=user.username, action="project.restored",
                     entity_type="project", entity_id=project.id, project_id=project.id,
                     before=before, after={"status": "active"})
        db.commit()
    db.refresh(project)
    return project


@router.post("/{project_id}/refresh", response_model=ProjectImportResult)
def refresh_project_source(project_id: uuid.UUID, db: Session = Depends(get_db),
                           user: CurrentUser = Depends(get_current_user)):
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    ensure_not_importing(project)
    if project.source_type != "git" or project.import_status != "ready" or not project.workspace_path:
        raise HTTPException(status_code=409, detail="Only successfully imported Git projects can be refreshed")
    workspace = ws.workspace_for(project.id)
    if project.workspace_path != str(workspace) or not workspace.is_dir() or not (workspace / ".git").is_dir():
        raise HTTPException(status_code=404, detail="Imported Git workspace was not found")
    dirty = ws.run_git(["git", "status", "--porcelain"], cwd=workspace)
    if dirty:
        raise HTTPException(status_code=409, detail="Workspace has local changes. Commit or discard them before refreshing")
    ws.run_git(["git", "pull", "--ff-only"], cwd=workspace, extra_env=imports.credential_env(db, project.credential_id))
    excluded = sorted(set(project.source_metadata.get("excluded_secret_files", []))
                      | set(ws.remove_secret_files_from_git_workspace(workspace)))
    result = ws.inspect_workspace(workspace)
    project.source_metadata = {**{k: v for k, v in result.items() if k != "files"},
                               "excluded_secret_files": excluded}
    record_audit(db, actor=user.username, action="project.refreshed", entity_type="project",
                 entity_id=project.id, project_id=project.id,
                 after={"file_count": result["file_count"], "excluded_secret_files": excluded})
    db.commit()
    db.refresh(project)
    return ProjectImportResult(**ProjectRead.model_validate(project).model_dump(), workspace_ready=True,
                               detected_languages=result["detected_languages"], file_count=result["file_count"],
                               readme_excerpt=result["readme_excerpt"])


@router.get("/{project_id}/context", response_model=ProjectContextRead)
def get_project_context(project_id: uuid.UUID, db: Session = Depends(get_db)):
    project = get_project_or_404(project_id, db)
    if not project.workspace_path or project.import_status != "ready":
        raise HTTPException(status_code=409, detail="Import a source code workspace before requesting project context")
    workspace = ws.workspace_for(project.id)
    if project.workspace_path != str(workspace) or not workspace.is_dir():
        raise HTTPException(status_code=404, detail="Project workspace was not found")
    details = ws.inspect_workspace(workspace)
    return ProjectContextRead(project_id=project.id, name=project.name, description=project.description,
        source_type=project.source_type, repository_url=project.repository_url,
        repository_branch=project.repository_branch, import_status=project.import_status,
        detected_languages=details["detected_languages"], file_count=details["file_count"],
        readme_excerpt=details["readme_excerpt"], files=details["files"])


@router.get("/{project_id}/summary", response_model=ProjectSummary)
def project_summary(project_id: uuid.UUID, db: Session = Depends(get_db)):
    project = get_project_or_404(project_id, db)
    requirements_count = db.scalar(select(func.count()).select_from(Requirement).where(Requirement.project_id == project_id)) or 0
    workflow_runs_count = db.scalar(select(func.count()).select_from(WorkflowRun).where(WorkflowRun.project_id == project_id)) or 0
    agent_runs_count = db.scalar(select(func.count()).select_from(AgentRun).where(AgentRun.project_id == project_id)) or 0
    return ProjectSummary(
        **ProjectRead.model_validate(project).model_dump(),
        requirements_count=requirements_count,
        workflow_runs_count=workflow_runs_count,
        agent_runs_count=agent_runs_count,
    )


@router.post("/{project_id}/requirements", response_model=RequirementRead, status_code=201)
def create_requirement(project_id: uuid.UUID, payload: RequirementCreate, db: Session = Depends(get_db),
                       user: CurrentUser = Depends(get_current_user)):
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    db.get(Project, project_id, with_for_update=True)  # serialize key allocation
    numbers = [int(k.split("-")[1]) for k in db.scalars(select(Requirement.key).where(
        Requirement.project_id == project_id)).all() if k.split("-")[-1].isdigit()]
    requirement = Requirement(project_id=project_id, key=f"R-{max(numbers, default=0) + 1}", **payload.model_dump())
    db.add(requirement)
    db.flush()
    record_audit(db, actor=user.username, action="requirement.created", entity_type="requirement",
                 entity_id=requirement.id, project_id=project_id,
                 after=snapshot(requirement, ("key", "title", "description", "source", "priority", "status")))
    db.commit()
    db.refresh(requirement)
    return requirement


@router.get("/{project_id}/requirements", response_model=list[RequirementRead])
def list_requirements(project_id: uuid.UUID, db: Session = Depends(get_db)):
    from app.services.analysis import card_summaries
    get_project_or_404(project_id, db)
    statement = select(Requirement).where(Requirement.project_id == project_id).order_by(Requirement.created_at.desc())
    cards = card_summaries(db, project_id)
    produced = _produced(db, project_id)
    return [RequirementRead.model_validate(r).model_copy(update={"analysis": cards.get(str(r.id)),
                                                                "produced": produced.get(r.id)})
            for r in db.scalars(statement).all()]


def _produced(db: Session, project_id: uuid.UUID) -> dict:
    """For each requirement, the epics -> stories -> tasks its analysis produced (drafts while it waits for approval;
    cancelled, superseded and rejected ones left out), with their status."""
    from app.models.backlog import Feature, Task, UserStory
    gone = ("cancelled", "superseded", "rejected")  # (an earlier analysis replaced by a re-analysis, or turned down)
    features = db.scalars(select(Feature).where(Feature.project_id == project_id, Feature.status.not_in(gone))
                          .order_by(Feature.created_at)).all()
    if not features:
        return {}
    stories = db.scalars(select(UserStory).where(UserStory.feature_id.in_([f.id for f in features]),
                                                 UserStory.status.not_in(gone)).order_by(UserStory.created_at)).all()
    tasks = db.scalars(select(Task).where(Task.story_id.in_([s.id for s in stories]) if stories else Task.id.is_(None),
                                          Task.status.not_in(gone)).order_by(Task.created_at)).all()
    by_story: dict = defaultdict(list)
    for t in tasks:
        by_story[t.story_id].append({"key": t.key, "title": t.title, "status": t.status, "type": t.type})
    by_feature: dict = defaultdict(list)
    for s in stories:
        by_feature[s.feature_id].append({"key": s.key, "title": s.title, "status": s.status,
                                         "tasks": by_story.get(s.id, [])})
    result: dict = {}
    for f in features:
        item = result.setdefault(f.requirement_id, {"epics": [], "stories": 0, "tasks": 0, "done": 0})
        epic_stories = by_feature.get(f.id, [])
        item["epics"].append({"key": f.key, "title": f.title, "status": f.status, "stories": epic_stories})
        item["stories"] += len(epic_stories)
        item["tasks"] += sum(len(s["tasks"]) for s in epic_stories)
        item["done"] += sum(t["status"] == "done" for s in epic_stories for t in s["tasks"])
    return result


@router.get("/{project_id}/audit-logs", response_model=list[AuditLogRead])
def list_audit_logs(project_id: uuid.UUID, limit: int = Query(default=100, ge=1, le=500),
                    db: Session = Depends(get_db)):
    get_project_or_404(project_id, db)
    statement = (select(AuditLog).where(AuditLog.project_id == project_id)
                 .order_by(AuditLog.created_at.desc()).limit(limit))
    return db.scalars(statement).all()


@router.post("/examples/{example}", response_model=ProjectRead, status_code=status.HTTP_202_ACCEPTED)
def create_example(example: str, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Create an example project (e.g. arabic-leave-portal): brief, idea analysis, approval and one analysed
    requirement, from handwritten content. The project appears at once; its analyses finish within seconds."""
    from app.examples.service import create

    project = create(db, example, user.username)
    member_service.add_owner(db, project.id, user)
    db.commit()
    return project
