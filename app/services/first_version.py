"""The Technology step at the start of a project's life cycle, before requirement analysis and any code:

1. the technology is suggested (by the idea analysis's Product Strategist, else from the words of the idea), and the
   owner confirms or changes it (app/services/stacks.py);
2. the project's first output is made from it: the app started from its template, a "hello world" showing the
   project's name and idea (app/services/app_template.py), committed on develop;
3. that becomes the first version (a Flutter app is built into its APK), so the owner sees at once that the project
   is set up the right way, and every later task builds on it.

Requirement analysis and the developer agents wait for the technology (settings.require_technology).
Kept in Project.code_settings["first_version"] = {"status": working | ready | failed, "message", "version", ...}.
"""
import logging
import threading
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.project import Project

log = logging.getLogger(__name__)


def require(project: Project, what: str) -> None:
    """Stop work that writes or plans code while the project has no technology."""
    from app.services import stacks
    if settings.require_technology and stacks.stack_of(project) is None:
        raise HTTPException(status_code=409, detail=f"Choose the project's technology first (the Idea page, step "
                                                    f"Technology & first version), then {what}")


def view(db: Session, project: Project) -> dict:
    from app.models.backlog import ProjectVersion
    from app.services import app_template, code_parts, stacks
    first_part = code_parts.parts(project)[0]["name"]
    state = dict((project.code_settings or {}).get("first_version") or {})
    if state.get("version_id"):
        version = db.get(ProjectVersion, uuid.UUID(state["version_id"]))
        if version is not None:
            state["version"] = {"id": str(version.id), "name": version.name, "status": version.status,
                                "build": (version.chosen or {}).get("build"), "error": version.error}
    return {"chosen": stacks.settings(project)[first_part], "suggestion": stacks.suggest(project),
            "presets": stacks.presets_view(), "started": app_template.started(project), "first": state,
            "required": settings.require_technology}


def _set_state(db: Session, project: Project, **values) -> None:
    project.code_settings = {**(project.code_settings or {}),
                             "first_version": {**((project.code_settings or {}).get("first_version") or {}), **values}}
    db.commit()


def confirm(db: Session, project: Project, preset: str, notes: str, make_first: bool, actor: str) -> dict:
    from app.services import app_template, code_parts
    first_part = code_parts.parts(project)[0]["name"]
    code_parts.update(db, project, {"stack": {first_part: {"preset": preset, "notes": notes}}}, actor)
    db.refresh(project)
    if make_first and preset:
        state = (project.code_settings or {}).get("first_version") or {}
        if state.get("status") == "working":
            raise HTTPException(status_code=409, detail="The first version is being made")
        if app_template.started(project):
            raise HTTPException(status_code=409, detail="The app is already started on develop: make a version "
                                                        "from the Releases tab instead")
        _set_state(db, project, status="working", message="Starting the app from its template…", by=actor,
                   started_at=datetime.now(timezone.utc).isoformat(), version_id=None, error=None)
        threading.Thread(target=_make_first, args=(project.id, actor), daemon=True,
                         name=f"first-version-{str(project.id)[:8]}").start()
    return view(db, project)


def _make_first(project_id: uuid.UUID, actor: str) -> None:
    from app.services import app_template, versions
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        try:
            result = app_template.start(db, project, None, [], actor)
            _set_state(db, project, message="Making the first version…", commit=result["commit"])
            made = versions.create(db, project.id, actor, first=True,
                                   notes="The first version: the app started from its technology's template, showing "
                                         "the project's name and idea. Every task builds on it.")
            db.refresh(project)
            _set_state(db, project, status="ready", version_id=str(made["id"]),
                       message=f"First version {made['name']} made from commit {result['commit'][:8]}",
                       finished_at=datetime.now(timezone.utc).isoformat())
        except HTTPException as exc:
            db.rollback()
            project = db.get(Project, project_id)
            _set_state(db, project, status="failed", error=str(exc.detail)[:2000], message="The first version was not made")
        except Exception as exc:  # noqa: BLE001  (shown on the page)
            log.exception("First version of %s failed", project_id)
            db.rollback()
            project = db.get(Project, project_id)
            _set_state(db, project, status="failed", error=str(exc)[:2000], message="The first version was not made")


def recover_interrupted() -> int:
    count = 0
    with SessionLocal() as db:
        for project in db.query(Project).all():
            state = (project.code_settings or {}).get("first_version") or {}
            if state.get("status") == "working":
                project.code_settings = {**project.code_settings, "first_version": {
                    **state, "status": "failed", "error": "Interrupted by a server restart; try again"}}
                count += 1
        db.commit()
    return count
