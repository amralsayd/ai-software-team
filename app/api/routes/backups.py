"""Export and import a project; back up and restore the whole system (admins)."""
import shutil
import tempfile
import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.routes.projects import get_project_or_404
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.services import backup
from app.services.audit import record_audit

router = APIRouter()


def _upload(file: UploadFile) -> Path:
    handle = tempfile.NamedTemporaryFile(delete=False, suffix=".zip", prefix="upload-")
    with handle:
        shutil.copyfileobj(file.file, handle)
    return Path(handle.name)


@router.get("/projects/{project_id}/export")
def export_project(project_id: uuid.UUID, cleanup: BackgroundTasks, db: Session = Depends(get_db),
                   user: CurrentUser = Depends(get_current_user)):
    """The project with all its data and files as one ZIP archive (import it here or on another installation)."""
    project = get_project_or_404(project_id, db)
    path = backup.export_project(db, project, user.username)
    record_audit(db, actor=user.username, action="project.exported", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"size": path.stat().st_size})
    db.commit()
    cleanup.add_task(path.unlink, missing_ok=True)
    stamp = backup.datetime.now(backup.timezone.utc).strftime("%Y%m%d-%H%M")
    return FileResponse(path, media_type="application/zip", filename=f"{project.machine_name}-export-{stamp}.zip")


@router.post("/projects/import/export-archive", status_code=status.HTTP_201_CREATED)
def import_project(file: UploadFile = File(...), db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """A new project from a project export (every id is new; members are matched by username)."""
    path = _upload(file)
    try:
        project_id = backup.import_project(db, path, user)
    finally:
        path.unlink(missing_ok=True)
    project = get_project_or_404(project_id, db)
    return {"id": project.id, "name": project.name, "machine_name": project.machine_name}


@router.get("/backups")
def list_backups():
    """System backups saved on the server, newest first."""
    return backup.list_backups()


@router.post("/backups", status_code=status.HTTP_201_CREATED)
def create_backup(label: str = Form(default=""), db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Back up every table and every workspace file into one archive saved on the server."""
    made = backup.create_backup(db, user.username, label[:40])
    record_audit(db, actor=user.username, action="system.backup_created", entity_type="system", entity_id=None,
                 project_id=None, after={"backup": made["name"], "size": made["size"]})
    db.commit()
    return made


@router.get("/backups/{name}")
def download_backup(name: str):
    path = backup.backup_path(name)
    return FileResponse(path, media_type="application/zip", filename=name)


@router.delete("/backups/{name}", status_code=status.HTTP_204_NO_CONTENT)
def delete_backup(name: str, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    backup.backup_path(name).unlink()
    record_audit(db, actor=user.username, action="system.backup_deleted", entity_type="system", entity_id=None,
                 project_id=None, after={"backup": name})
    db.commit()


def _confirmed(confirm: str) -> None:
    if confirm.strip().upper() != "RESTORE":
        raise HTTPException(status_code=422, detail="Type RESTORE to confirm: the database and files are replaced")


@router.post("/backups/{name}/restore")
def restore_backup(name: str, confirm: str = Form(...), db: Session = Depends(get_db),
                   user: CurrentUser = Depends(get_current_user)):
    """Replace the whole database and the workspace files with this backup (a backup of the current state is taken
    first). Everyone may need to sign in again."""
    _confirmed(confirm)
    path = backup.backup_path(name)
    copy = Path(tempfile.mkstemp(suffix=".zip")[1])
    shutil.copyfile(path, copy)  # the backups folder is kept, but read from a copy anyway
    try:
        return backup.restore(db, copy, user.username)
    finally:
        copy.unlink(missing_ok=True)


@router.post("/backups/restore-upload")
def restore_upload(file: UploadFile = File(...), confirm: str = Form(...), db: Session = Depends(get_db),
                   user: CurrentUser = Depends(get_current_user)):
    """Restore from a backup file you upload (it is also kept with the other backups)."""
    _confirmed(confirm)
    path = _upload(file)
    try:
        manifest = backup.read_manifest(path)
        if manifest.get("kind") == "system":
            kept = backup.backups_dir() / f"backup-uploaded-{backup.datetime.now(backup.timezone.utc):%Y%m%d-%H%M%S}.zip"
            shutil.copyfile(path, kept)
        return backup.restore(db, path, user.username)
    finally:
        path.unlink(missing_ok=True)
