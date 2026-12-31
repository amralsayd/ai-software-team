"""Background import jobs for existing projects.

Jobs run in a small in-process thread pool. Their state lives on the project row
(import_status / import_stage / import_progress / import_error), so the API can
report progress and a restart can mark interrupted jobs as failed.

Status: queued -> importing -> ready | failed
Stage:  queued -> cloning | extracting -> scanning -> done | failed
"""
import logging
import shutil
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.credential import RepositoryCredential
from app.models.project import Project
from app.services import workspace as ws
from app.services.audit import record_audit
from app.services.credentials import decrypt_token, git_auth_env

logger = logging.getLogger(__name__)
_executor = ThreadPoolExecutor(max_workers=settings.import_max_concurrent, thread_name_prefix="project-import")
INTERRUPTED_MESSAGE = "Import was interrupted by a server restart. Retry the import."


def submit(job, *args) -> None:
    _executor.submit(job, *args)


def _set_progress(db: Session, project: Project, *, stage: str, progress: int, status: str = "importing") -> None:
    project.import_status = status
    project.import_stage = stage
    project.import_progress = progress
    db.commit()


def _complete(db: Session, project: Project, workspace: Path, actor: str, excluded: list[str]) -> None:
    _set_progress(db, project, stage="scanning", progress=90)
    metadata = ws.inspect_workspace(workspace)
    project.workspace_path = str(workspace)
    project.import_status = "ready"
    project.import_stage = "done"
    project.import_progress = 100
    project.import_error = None
    project.source_metadata = {**{k: v for k, v in metadata.items() if k != "files"},
                               "excluded_secret_files": excluded}
    record_audit(db, actor=actor, action="project.imported", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"source_type": project.source_type,
                                               "file_count": metadata["file_count"],
                                               "excluded_secret_files": excluded})
    db.commit()


def _fail(db: Session, project_id: uuid.UUID, workspace: Path, actor: str, exc: Exception) -> None:
    db.rollback()
    shutil.rmtree(workspace, ignore_errors=True)
    if isinstance(exc, HTTPException):
        message = str(exc.detail)
    else:
        logger.exception("Import of project %s failed", project_id)
        message = "Unexpected error during import; see server logs"
    project = db.get(Project, project_id)
    if project is None:
        return
    project.import_status = "failed"
    project.import_stage = "failed"
    project.import_error = message
    project.workspace_path = None
    record_audit(db, actor=actor, action="project.import_failed", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"error": message})
    db.commit()


def credential_env(db: Session, credential_id: uuid.UUID | None) -> dict[str, str] | None:
    if credential_id is None:
        return None
    credential = db.get(RepositoryCredential, credential_id)
    if credential is None:
        raise HTTPException(status_code=409, detail="The repository credential for this project was deleted")
    credential.last_used_at = datetime.now(timezone.utc)
    return git_auth_env(credential.host, decrypt_token(credential.token_encrypted))


def run_git_import(project_id: uuid.UUID, actor: str) -> None:
    workspace = ws.workspace_for(project_id)
    with SessionLocal() as db:
        try:
            project = db.get(Project, project_id)
            if project is None:
                return
            _set_progress(db, project, stage="cloning", progress=10)
            env = credential_env(db, project.credential_id)
            db.commit()
            shutil.rmtree(workspace, ignore_errors=True)
            workspace.parent.mkdir(parents=True, exist_ok=True)
            ws.clone_repository(project.repository_url, project.repository_branch, workspace, env)
            _set_progress(db, project, stage="scanning", progress=70)
            excluded = ws.remove_secret_files_from_git_workspace(workspace)
            _complete(db, project, workspace, actor, excluded)
        except Exception as exc:  # noqa: BLE001 - every failure must be recorded on the project
            _fail(db, project_id, workspace, actor, exc)


def run_archive_import(project_id: uuid.UUID, archive_path: Path, actor: str) -> None:
    workspace = ws.workspace_for(project_id)
    with SessionLocal() as db:
        try:
            project = db.get(Project, project_id)
            if project is None:
                return
            _set_progress(db, project, stage="extracting", progress=5)
            shutil.rmtree(workspace, ignore_errors=True)
            workspace.parent.mkdir(parents=True, exist_ok=True)
            last_reported = [5]

            def on_progress(done: int, total: int) -> None:
                percent = 5 + int(80 * done / max(total, 1))
                if percent - last_reported[0] >= 5 or done == total:
                    last_reported[0] = percent
                    _set_progress(db, project, stage="extracting", progress=percent)

            excluded = ws.safe_extract_zip(archive_path, workspace, on_progress)
            _complete(db, project, workspace, actor, excluded)
        except Exception as exc:  # noqa: BLE001
            _fail(db, project_id, workspace, actor, exc)
        finally:
            archive_path.unlink(missing_ok=True)


def recover_interrupted_imports() -> int:
    """Mark jobs that were queued or running when the server stopped as failed."""
    with SessionLocal() as db:
        result = db.execute(
            update(Project)
            .where(Project.import_status.in_(("queued", "importing")))
            .values(import_status="failed", import_stage="failed", import_error=INTERRUPTED_MESSAGE)
        )
        db.commit()
        return result.rowcount or 0
