"""A project's resources on this machine: stop it, release what it uses, or remove it (with a backup to restore).

    stop      every analysis, sprint run, developer agent, review and test of the project stops, its sandboxes are
              removed, and the project is "paused": nothing new starts for it (the database refuses to start or resume
              a run of a stopped project) until it is resumed. Everything is kept.
    release   stop, then free the disk: every working copy of its tasks, sprints and builds, the agents' copies of
              its branches, and (on request) its technology's image when no other project uses it. Kept: the
              database (backlog, history), the Git repository with every branch, the project folder (docs, releases).
              Resuming makes the copies again when they are needed.
    remove    release, then save a complete backup of the project (its rows, its Git repository, its files and
              releases) in the backups folder, and delete the project and all its files. The backup is restored as
              a project again (with new ids). Without a backup the project is gone for good: its name must be typed.
    resume    the project is active again.

Automatic release: a project may ask to be released after N days without activity (no run, no change); the platform
checks every half hour (auto_release_loop).
"""
import logging
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from app.models.project import Project
from app.models.workflow import WorkflowRun
from app.services.audit import record_audit

log = logging.getLogger(__name__)
STOPPED = "paused"
WORKING = ("queued", "running")
CHECK_SECONDS = 1800


# --- a stopped project starts nothing ---------------------------------------------------------------------------

class ProjectStopped(HTTPException):
    def __init__(self):
        super().__init__(status_code=409, detail="The project is stopped: resume it first (Resources)")


def _project_status(connection, project_id) -> str | None:
    return connection.execute(select(Project.status).where(Project.id == project_id)).scalar()


@event.listens_for(WorkflowRun, "before_insert")
def _no_new_run(mapper, connection, run) -> None:  # noqa: ARG001
    if run.status in WORKING and run.project_id and _project_status(connection, run.project_id) == STOPPED:
        raise ProjectStopped()


@event.listens_for(WorkflowRun, "before_update")
def _no_resumed_run(mapper, connection, run) -> None:  # noqa: ARG001
    from sqlalchemy import inspect
    history = inspect(run).attrs.status.history
    if history.has_changes() and run.status in WORKING and not any(s in WORKING for s in history.deleted or []) \
            and _project_status(connection, run.project_id) == STOPPED:
        raise ProjectStopped()


# --- state ------------------------------------------------------------------------------------------------------

def settings_of(project: Project) -> dict:
    return dict((project.code_settings or {}).get("resources") or {})


def _save(project: Project, **values) -> None:
    project.code_settings = {**(project.code_settings or {}), "resources": {**settings_of(project), **values}}


def last_activity(db: Session, project: Project) -> datetime | None:
    latest = db.scalar(select(func.max(WorkflowRun.updated_at)).where(WorkflowRun.project_id == project.id))
    candidates = [t for t in (latest, getattr(project, "updated_at", None), project.created_at) if t is not None]
    return max(candidates) if candidates else None


def view(db: Session, project: Project) -> dict:
    s = settings_of(project)
    last = last_activity(db, project)
    state = "archived" if project.status == "archived" else "released" if project.status == STOPPED and s.get(
        "released_at") else "stopped" if project.status == STOPPED else "active"
    return {"state": state, "status": project.status, "stopped_at": s.get("stopped_at"), "stopped_by": s.get("stopped_by"),
            "released_at": s.get("released_at"), "auto_release_days": int(s.get("auto_release_days") or 0),
            "last_activity": last.isoformat() if last else None}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- actions ----------------------------------------------------------------------------------------------------

def stop(db: Session, project: Project, actor: str) -> dict:
    from app.services import resources
    if project.status == "archived":
        raise HTTPException(status_code=409, detail="The project is archived")
    project.status = STOPPED  # first: nothing new starts while the work stops
    _save(project, stopped_at=_now(), stopped_by=actor)
    db.commit()
    work = resources._stop_work(db, project, actor)
    sandboxes = []
    if resources.docker_enabled():
        try:
            sandboxes = resources.project_action(db, project, "stop_sandboxes", actor).get("removed", [])
        except HTTPException:
            db.rollback()
    record_audit(db, actor=actor, action="project.stopped", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"work": work, "sandboxes": sandboxes})
    db.commit()
    return {"stopped": True, "work": work, "sandboxes": sandboxes}


def resume(db: Session, project: Project, actor: str) -> dict:
    if project.status == "archived":
        raise HTTPException(status_code=409, detail="The project is archived: restore it first")
    project.status = "active"
    _save(project, stopped_at=None, stopped_by=None, released_at=None)
    record_audit(db, actor=actor, action="project.resumed", entity_type="project", entity_id=project.id,
                 project_id=project.id)
    db.commit()
    return {"resumed": True}


def _wait_idle(db: Session, project: Project, seconds: float = 60) -> bool:
    """The project's runs end after a stop (an agent may take a moment to notice)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        db.expire_all()
        busy = db.scalar(select(func.count()).select_from(WorkflowRun).where(
            WorkflowRun.project_id == project.id, WorkflowRun.status.in_((*WORKING, "stopping")))) or 0
        if not busy:
            return True
        time.sleep(1)
    return False


def release(db: Session, project: Project, actor: str, remove_image: bool = False) -> dict:
    from app.llm.reading import SNAPSHOTS
    from app.services import resources, stacks
    from app.services.versions import project_folder
    stopped = stop(db, project, actor) if project.status != STOPPED else {"stopped": True}
    if not _wait_idle(db, project):
        raise HTTPException(status_code=409, detail="The project's work is still stopping; try again in a minute")
    cleaned = resources._clean(db, project, everything=True)
    copies = project_folder(project) / SNAPSHOTS
    copies_bytes = resources.folder_size(copies)["bytes"] if copies.is_dir() else 0
    shutil.rmtree(copies, ignore_errors=True)
    image = {"removed": False}
    tag = (stacks.image_for(project) or {}).get("image") or (stacks.stack_of(project) or {}).get("image")
    if remove_image and tag and resources.docker_enabled():
        others = sorted(p.name for p in db.scalars(select(Project).where(Project.id != project.id)).all()
                        if tag in {(stacks.image_for(p) or {}).get("image"), (stacks.stack_of(p) or {}).get("image")})
        report = resources.docker_report(fresh=True) or {}
        found = next((i for i in report.get("images", []) if tag in i["tags"]), None)
        if others:
            image = {"removed": False, "image": tag, "reason": f"used by {', '.join(others)}"}
        elif found:
            try:
                resources._executor("/resources/action", {"kind": "image", "target": found["id"], "action": "remove"},
                                    timeout=150)
                image = {"removed": True, "image": tag, "freed_bytes": found.get("size_bytes") or 0}
            except HTTPException as exc:
                image = {"removed": False, "image": tag, "reason": str(exc.detail)}
    project = db.get(Project, project.id)
    _save(project, released_at=_now())
    result = {**stopped, "working_copies": cleaned["removed"],
              "freed_bytes": cleaned["freed_bytes"] + copies_bytes + (image.get("freed_bytes") or 0), "image": image}
    record_audit(db, actor=actor, action="project.released", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={k: v for k, v in result.items() if k != "work"})
    db.commit()
    resources.forget(f"project:{project.id}")
    resources.forget("docker")
    return result


def _project_paths(db: Session, project: Project) -> list:
    """Every folder of the project on this machine."""
    from app.execution import repo as repos
    from app.models.deliverable import Deliverable
    from app.services import project_files
    from app.services.workspace import workspace_root
    root, pid = workspace_root(), str(project.id)
    paths = [repos.dev_root(project.id), root / pid, root / ".design-assets" / pid, root / ".project-assets" / pid,
             root / ".project-versions" / pid]
    paths += [root / ".deliverables" / str(d) for d in db.scalars(select(Deliverable.id).where(
        Deliverable.project_id == project.id)).all()]
    if project_files.enabled():
        paths.append(project_files.project_dir(project))
    return [p for p in paths if p.exists()]


def remove(db: Session, project: Project, actor: str, keep_backup: bool = True, confirm: str = "") -> dict:
    from app.services import backup, resources
    if not keep_backup and confirm.strip() != project.name:
        raise HTTPException(status_code=422, detail="Without a backup, type the project's name to delete it for good")
    released = release(db, project, actor)
    archive = None
    if keep_backup:
        path = backup.export_project(db, project, actor, with_releases=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        target = backup.project_archives_dir() / f"{project.machine_name}-{stamp}.zip"
        shutil.move(str(path), target)
        archive = backup.describe(target)
    name, pid = project.name, project.id
    paths = _project_paths(db, project)
    record_audit(db, actor=actor, action="project.removed", entity_type="project", entity_id=pid, project_id=None,
                 after={"name": name, "backup": archive["name"] if archive else None,
                        "freed_bytes": released["freed_bytes"]})
    db.delete(project)
    db.commit()
    for path in paths:
        shutil.rmtree(path, ignore_errors=True)
    resources.forget()
    return {"removed": True, "name": name, "backup": archive}


# --- automatic release -------------------------------------------------------------------------------------------

def set_auto_release(db: Session, project: Project, days: int, actor: str) -> dict:
    if days < 0 or days > 365:
        raise HTTPException(status_code=422, detail="Between 0 (off) and 365 days")
    _save(project, auto_release_days=days)
    record_audit(db, actor=actor, action="project.auto_release", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"days": days})
    db.commit()
    return view(db, project)


def release_idle(db: Session, now: datetime | None = None) -> list[str]:
    """Release the active projects whose chosen idle time has passed. Returns their names."""
    now = now or datetime.now(timezone.utc)
    done = []
    for project in db.scalars(select(Project).where(Project.status == "active")).all():
        days = int(settings_of(project).get("auto_release_days") or 0)
        if days <= 0:
            continue
        busy = db.scalar(select(func.count()).select_from(WorkflowRun).where(
            WorkflowRun.project_id == project.id, WorkflowRun.status.in_((*WORKING, "stopping", "waiting")))) or 0
        last = last_activity(db, project)
        if busy or last is None or now - last < timedelta(days=days):
            continue
        try:
            release(db, project, f"platform (no activity for {days} days)")
            done.append(project.name)
        except Exception:  # noqa: BLE001  (one project's problem does not stop the others)
            db.rollback()
            log.exception("Automatic release of %s failed", project.id)
    return done


def auto_release_loop() -> None:
    from app.db.session import SessionLocal

    def loop():
        while True:
            time.sleep(CHECK_SECONDS)
            try:
                with SessionLocal() as db:
                    released = release_idle(db)
                if released:
                    log.info("Released idle projects: %s", ", ".join(released))
            except Exception:  # noqa: BLE001
                log.exception("The idle-project check failed")
    threading.Thread(target=loop, daemon=True, name="project-auto-release").start()
