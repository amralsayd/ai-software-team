"""Graphic design for tasks: ask the optional Graphic Designer, see the variants, choose the one to use."""
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.design_specs import GRAPHIC_DESIGNER
from app.api.routes.analysis import WorkflowRunRead, _run_read
from app.api.routes.projects import ensure_writable, get_project_or_404
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.llm.catalog import ModelSelection
from app.models.backlog import Task
from app.models.design import DesignAsset
from app.models.workflow import WorkflowRun
from app.services import graphics

router = APIRouter()
MEDIA = {"svg": "image/svg+xml", "png": "image/png", "desktop.png": "image/png", "mobile.png": "image/png", "gif": "image/gif", "html": "text/html; charset=utf-8",
         "md": "text/markdown; charset=utf-8"}
Role = Literal["graphic_designer", "task_ux_designer", "ui_designer"]


class GraphicsRequest(BaseModel):
    role: Role = Field(default="graphic_designer", description="Which design role to ask")
    devices: Literal["mobile", "desktop", "both"] = Field(default="both", description="UI Designer: screens for")
    kind: Literal["logo", "icon", "icon_set", "illustration", "animation"] = "logo"
    formats: list[Literal["svg", "png", "gif"]] = Field(default_factory=lambda: ["svg", "png"])
    variants: int = Field(default=3, ge=1, le=4)
    notes: str = Field(default="", max_length=4000, description="Style, colours, mood, what to avoid")
    models: ModelSelection | None = None
    context_override: str | None = Field(default=None, max_length=60000,
                                         description="The inputs as you edited them after the preview (used as they are)")


def _task(db: Session, project_id: uuid.UUID, task_key: str) -> Task:
    task = db.scalar(select(Task).where(Task.project_id == project_id, Task.key == task_key.upper()))
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@router.get("/projects/{project_id}/tasks/{task_key}/graphics")
def task_graphics(project_id: uuid.UUID, task_key: str, db: Session = Depends(get_db)):
    """The design roles (on or off, suggested or not, and why), and every variant made for the task."""
    project = get_project_or_404(project_id, db)
    task = _task(db, project_id, task_key)
    runs = db.scalars(select(WorkflowRun).where(WorkflowRun.workflow_type == graphics.WORKFLOW_TYPE,
                                                WorkflowRun.status != "cleared",
                                                WorkflowRun.state_snapshot["task_id"].as_string() == str(task.id))
                      .order_by(WorkflowRun.created_at.desc())).all()
    assets = db.scalars(select(DesignAsset).where(DesignAsset.task_id == task.id)
                        .order_by(DesignAsset.created_at.desc(), DesignAsset.variant)).all()
    suggested = graphics.suggestions(task)
    from app.services import task_outputs
    inputs = {role: [{"role": u["role"], "name": u["asset"].name, "chosen": u["chosen"], "design_asset_id": u["asset"].id}
                     for u in graphics.upstream(db, task, role)] for role in graphics.ROLE_ORDER}
    return {"task": {"key": task.key, "title": task.title, "type": task.type, "needs_graphics": task.needs_graphics},
            "enabled": graphics.enabled(project), "suggestion": graphics.suggestion(task),
            "roles": {role: {"label": info["label"], "enabled": graphics.enabled(project, role), **suggested[role],
                             "inputs": inputs[role]} for role, info in graphics.ROLES.items()},
            "from_dependencies": task_outputs.for_dependents(db, task),
            "runs": [{**_run_read(db, r, [graphics.ROLES[r.state_snapshot.get("role", "graphic_designer")]["spec"]]).model_dump(mode="json"),
                      "request": {k: r.state_snapshot.get(k) for k in ("role", "kind", "formats", "variants", "notes",
                                                                       "base_asset_id", "base_name", "feedback", "devices",
                                                                       "waiting_for", "waited_for", "retry_of")},
                "assets": [graphics.read(db, a) for a in assets if a.workflow_run_id == r.id]} for r in runs],
            "selected": [{**graphics.read(db, a), "repo_paths": [graphics.repo_path(task, a, f) for f in sorted(a.files)]}
                         for a in assets if a.status == "selected"]}


@router.post("/projects/{project_id}/tasks/{task_key}/graphics", response_model=WorkflowRunRead,
             status_code=status.HTTP_202_ACCEPTED)
def ask_for_graphics(project_id: uuid.UUID, task_key: str, payload: GraphicsRequest, db: Session = Depends(get_db),
                     user: CurrentUser = Depends(get_current_user)):
    """Ask a design role for variants: the Graphic Designer (SVG, with PNG and animated GIF rendered from it), the
    UX Designer (flow and states) or the UI Designer (screen mockups)."""
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    if payload.models:
        payload.models.validate_for([payload.role])
    task = _task(db, project_id, task_key)
    run = graphics.start(db, task, user.username, payload.kind, list(payload.formats), payload.variants, payload.notes,
                         payload.models, role=payload.role, devices=payload.devices,
                         context_override=payload.context_override)
    return _run_read(db, run, [graphics.ROLES[payload.role]["spec"]])


@router.post("/projects/{project_id}/tasks/{task_key}/graphics/preview")
def preview_graphics(project_id: uuid.UUID, task_key: str, payload: GraphicsRequest, db: Session = Depends(get_db),
                     user: CurrentUser = Depends(get_current_user)):
    """What the design role would receive for this request (its instructions and the context), without running it.
    Edit the context and send it back as `context_override` to run with it."""
    get_project_or_404(project_id, db)
    task = _task(db, project_id, task_key)
    return graphics.preview(db, task, user.username, payload.kind, list(payload.formats), payload.variants,
                            payload.notes, payload.models, role=payload.role, devices=payload.devices)


@router.post("/projects/{project_id}/tasks/{task_key}/design/suggested", status_code=status.HTTP_202_ACCEPTED)
def ask_suggested_roles(project_id: uuid.UUID, task_key: str, db: Session = Depends(get_db),
                        user: CurrentUser = Depends(get_current_user)):
    """Ask every design role the platform suggests for this task (and that is on), with their default request."""
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    task = _task(db, project_id, task_key)
    started, skipped = [], []
    defaults = {"graphic_designer": ("logo", ["svg", "png"], 3), "task_ux_designer": ("flow", [], 1),
                "ui_designer": ("screens", [], 2)}
    for role, info in graphics.suggestions(task).items():
        if not info["suggested"]:
            continue
        if not graphics.enabled(project, role):
            skipped.append({"role": role, "reason": "off for this project"})
            continue
        kind, formats, variants = defaults[role]
        if role == "graphic_designer" and graphics.KEYWORDS.search(task.title or "") and "icon" in task.title.lower():
            kind = "icon"
        try:
            run = graphics.start(db, task, user.username, kind, formats, variants, "", role=role)
            started.append({"role": role, "workflow_run_id": str(run.id)})
        except HTTPException as exc:
            db.rollback()
            skipped.append({"role": role, "reason": exc.detail})
    if not started and not skipped:
        raise HTTPException(status_code=409, detail="No design role is suggested for this task; ask one yourself")
    return {"started": started, "skipped": skipped}


class ImproveRequest(BaseModel):
    feedback: str = Field(min_length=2, max_length=4000, description="What to change or improve in this design")
    variants: int = Field(default=2, ge=1, le=4)
    models: ModelSelection | None = None
    context_override: str | None = Field(default=None, max_length=60000,
                                         description="The inputs as you edited them after the preview (used as they are)")


def _asset(db: Session, design_asset_id: uuid.UUID) -> DesignAsset:
    asset = db.get(DesignAsset, design_asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="Design not found")
    return asset


@router.get("/design-assets/{design_asset_id}/file")
def design_file(design_asset_id: uuid.UUID,
                format: Literal["svg", "png", "gif", "html", "md", "desktop.png", "mobile.png"] = "svg",
                download: bool = False, db: Session = Depends(get_db)):
    asset = _asset(db, design_asset_id)
    if format in ("desktop.png", "mobile.png") and format not in (asset.files or {}) and "html" in (asset.files or {}):
        # a UI mockup made before screenshots existed: take them now
        from app.services import screenshots
        if not screenshots.available():
            raise HTTPException(status_code=404, detail="Screenshots are not available on this server")
        try:
            screenshots.make_for(asset, graphics.workspace_root())
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=404, detail=f"Could not take a screenshot: {exc}") from None
        db.commit()
    try:
        path = graphics.asset_path(asset, format)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"No {format} file for this design") from None
    # no scripts, no outside requests; HTML mockups are also sandboxed (no same origin, no forms, no navigation)
    headers = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox",
               "X-Content-Type-Options": "nosniff"}
    return FileResponse(path, media_type=MEDIA[format], headers=headers,
                        filename=f"{asset.name}.{format}" if download else None)


@router.post("/design-assets/{design_asset_id}/select")
def select_design(design_asset_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Use this variant for the task (the task's other variants are not used)."""
    asset = _asset(db, design_asset_id)
    ensure_writable(get_project_or_404(asset.project_id, db))
    return graphics.read(db, graphics.select_asset(db, asset, user.username))


@router.post("/design-assets/{design_asset_id}/improve", response_model=WorkflowRunRead, status_code=status.HTTP_202_ACCEPTED)
def improve_design(design_asset_id: uuid.UUID, payload: ImproveRequest, db: Session = Depends(get_db),
                   user: CurrentUser = Depends(get_current_user)):
    """Revise this variant (selected or not) following your feedback, by the role that made it; the new versions wait
    for your choice."""
    asset = _asset(db, design_asset_id)
    ensure_writable(get_project_or_404(asset.project_id, db))
    if payload.models:
        payload.models.validate_for([asset.role])
    task, args = _improve_args(db, asset, payload)
    run = graphics.start(db, task, user.username, *args, base=asset, feedback=payload.feedback, role=asset.role,
                         devices=_source(db, asset).get("devices", "both"), context_override=payload.context_override)
    return _run_read(db, run, [graphics.ROLES[asset.role]["spec"]])


def _source(db: Session, asset: DesignAsset) -> dict:
    source = db.get(WorkflowRun, asset.workflow_run_id)
    return source.state_snapshot if source else {}


def _improve_args(db: Session, asset: DesignAsset, payload: "ImproveRequest"):
    request = _source(db, asset)
    return db.get(Task, asset.task_id), (asset.kind, list(request.get("formats") or ["svg", "png"]), payload.variants,
                                         request.get("notes", ""),
                                         payload.models or ModelSelection.model_validate(request.get("models") or {}))


@router.post("/design-assets/{design_asset_id}/improve/preview")
def preview_improvement(design_asset_id: uuid.UUID, payload: ImproveRequest, db: Session = Depends(get_db),
                        user: CurrentUser = Depends(get_current_user)):
    """What the role would receive to improve this design (the design itself and your notes), without running it."""
    asset = _asset(db, design_asset_id)
    get_project_or_404(asset.project_id, db)
    task, args = _improve_args(db, asset, payload)
    return graphics.preview(db, task, user.username, *args, base=asset, feedback=payload.feedback, role=asset.role,
                            devices=_source(db, asset).get("devices", "both"))


@router.post("/design-runs/{run_id}/retry", response_model=WorkflowRunRead, status_code=status.HTTP_202_ACCEPTED)
def retry_design_run(run_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Run a failed or stopped design run again with the same request, models and inputs."""
    run = db.get(WorkflowRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Design run not found")
    ensure_writable(get_project_or_404(run.project_id, db))
    new = graphics.retry(db, run, user.username)
    return _run_read(db, new, [graphics.ROLES[new.state_snapshot.get("role", "graphic_designer")]["spec"]])


@router.delete("/design-runs/{run_id}")
def clear_design_run(run_id: uuid.UUID, force: bool = False, db: Session = Depends(get_db),
                     user: CurrentUser = Depends(get_current_user)):
    """Clear a design run's results (useless or empty): its variants and files are deleted and it leaves the list.
    The run stays in the history. `force` also clears the design chosen for the task."""
    run = db.get(WorkflowRun, run_id)
    if run is None or run.workflow_type != graphics.WORKFLOW_TYPE:
        raise HTTPException(status_code=404, detail="Design run not found")
    ensure_writable(get_project_or_404(run.project_id, db))
    run = graphics.clear_run(db, run, user.username, force)
    return {"workflow_run_id": run.id, "status": run.status, "cleared": run.state_snapshot.get("cleared")}


@router.delete("/design-assets/{design_asset_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_design(design_asset_id: uuid.UUID, force: bool = False, db: Session = Depends(get_db),
                  user: CurrentUser = Depends(get_current_user)):
    """Remove one variant and its files. `force` also removes the design chosen for the task."""
    asset = _asset(db, design_asset_id)
    ensure_writable(get_project_or_404(asset.project_id, db))
    graphics.remove_asset(db, asset, user.username, force)


@router.post("/design-assets/{design_asset_id}/unselect")
def unselect_design(design_asset_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    asset = _asset(db, design_asset_id)
    ensure_writable(get_project_or_404(asset.project_id, db))
    return graphics.read(db, graphics.unselect(db, asset, user.username))


# --- linked inputs: attachments of other tasks used by this task -------------------------------------------------

class LinkInput(BaseModel):
    design_asset_id: uuid.UUID
    note: str = Field(default="", max_length=2000, description="How the task should use it (optional)")


@router.get("/projects/{project_id}/tasks/{task_key}/inputs")
def task_inputs_list(project_id: uuid.UUID, task_key: str, db: Session = Depends(get_db)):
    """Attachments of other tasks linked to this task as input, and the ones that can be linked."""
    from app.services import task_inputs
    get_project_or_404(project_id, db)
    task = _task(db, project_id, task_key)
    return {"linked": task_inputs.linked(db, task), "available": task_inputs.available(db, task)}


@router.post("/projects/{project_id}/tasks/{task_key}/inputs")
def task_inputs_add(project_id: uuid.UUID, task_key: str, payload: LinkInput, db: Session = Depends(get_db),
                    user: CurrentUser = Depends(get_current_user)):
    """Link another task's attachment (a logo, icons, a UX spec, a UI mockup) to this task as input."""
    from app.services import task_inputs
    ensure_writable(get_project_or_404(project_id, db))
    task = _task(db, project_id, task_key)
    return {"linked": task_inputs.add(db, task, payload.design_asset_id, payload.note, user.username),
            "available": task_inputs.available(db, task)}


@router.delete("/projects/{project_id}/tasks/{task_key}/inputs/{design_asset_id}")
def task_inputs_remove(project_id: uuid.UUID, task_key: str, design_asset_id: uuid.UUID, db: Session = Depends(get_db),
                       user: CurrentUser = Depends(get_current_user)):
    from app.services import task_inputs
    ensure_writable(get_project_or_404(project_id, db))
    task = _task(db, project_id, task_key)
    return {"linked": task_inputs.remove(db, task, design_asset_id, user.username),
            "available": task_inputs.available(db, task)}
