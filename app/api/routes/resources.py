"""Resources: what the platform and each project use on this machine, and the actions to free them."""
import uuid
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.routes.projects import get_project_or_404
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.services import project_lifecycle, resources

router = APIRouter()


@router.get("/resources")
def system(fresh: bool = False, db: Session = Depends(get_db)):
    """Disk, instances and their containers, sandboxes, images, volumes and every project's size (admins)."""
    return resources.system_usage(db, fresh)


@router.post("/resources/containers/{target}/{action}")
def container(target: str, action: Literal["stop", "start", "restart", "pause", "unpause", "remove"],
              db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """A container of another instance, or a sandbox (never the instance that runs this website)."""
    return resources.docker_action(db, "container", target, action, user.username)


@router.post("/resources/images/{target}/remove")
def remove_image(target: str, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """An image no container uses: a technology's environment, a sandbox image, or an unnamed one."""
    return resources.docker_action(db, "image", target, "remove", user.username)


@router.get("/projects/{project_id}/resources")
def project(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """The project's folders, working copies, database rows, AI usage, running work, sandboxes and image."""
    return resources.project_usage(db, get_project_or_404(project_id, db))


@router.post("/projects/{project_id}/resources/{action}")
def project_action(project_id: uuid.UUID,
                   action: Literal["stop_work", "stop_sandboxes", "clean", "reset_worktrees", "stop_project", "resume",
                                   "release"],
                   remove_image: bool = False, db: Session = Depends(get_db),
                   user: CurrentUser = Depends(get_current_user)):
    """stop_project: stop everything and start nothing new until resume; release: stop, then free its working copies
    (and its technology's image when asked and no other project uses it), keeping its data."""
    project = get_project_or_404(project_id, db)
    if action == "stop_project":
        return project_lifecycle.stop(db, project, user.username)
    if action == "resume":
        return project_lifecycle.resume(db, project, user.username)
    if action == "release":
        return project_lifecycle.release(db, project, user.username, remove_image=remove_image)
    return resources.project_action(db, project, action, user.username)


class AutoRelease(BaseModel):
    auto_release_days: int = Field(ge=0, le=365, description="Release the project's resources after this many days "
                                                              "without activity; 0 = never")


@router.put("/projects/{project_id}/resources/settings")
def project_settings(project_id: uuid.UUID, payload: AutoRelease, db: Session = Depends(get_db),
                     user: CurrentUser = Depends(get_current_user)):
    return project_lifecycle.set_auto_release(db, get_project_or_404(project_id, db), payload.auto_release_days,
                                              user.username)


class Removal(BaseModel):
    keep_backup: bool = True
    confirm: str = Field(default="", description="The project's name, required when no backup is kept")


@router.post("/projects/{project_id}/remove")
def remove_project(project_id: uuid.UUID, payload: Removal, db: Session = Depends(get_db),
                   user: CurrentUser = Depends(get_current_user)):
    """Remove the project from this machine: release it, save a backup (unless refused), delete it and its files."""
    return project_lifecycle.remove(db, get_project_or_404(project_id, db), user.username, payload.keep_backup,
                                   payload.confirm)


@router.get("/project-archives")
def project_archives():
    """Backups of removed projects, to restore."""
    from app.services import backup
    return backup.list_project_archives()


@router.post("/project-archives/{name}/restore", status_code=201)
def restore_project_archive(name: str, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    from app.services import backup
    from app.services.audit import record_audit
    project_id = backup.import_project(db, backup.project_archive_path(name), user)
    project = get_project_or_404(project_id, db)
    record_audit(db, actor=user.username, action="project.restored_from_backup", entity_type="project",
                 entity_id=project.id, project_id=project.id, after={"backup": name})
    db.commit()
    return {"id": project.id, "name": project.name, "machine_name": project.machine_name}


@router.delete("/project-archives/{name}", status_code=204)
def delete_project_archive(name: str, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    from app.services import backup
    from app.services.audit import record_audit
    backup.project_archive_path(name).unlink()
    record_audit(db, actor=user.username, action="project.backup_deleted", entity_type="platform", entity_id=name[:80])
    db.commit()
