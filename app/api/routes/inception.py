"""Project brief images and the idea-analysis (inception) stage."""
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.inception_specs import INCEPTION_PIPELINE
from app.agents.specs import PIPELINE
from app.api.routes.analysis import RetryRequest, WorkflowRunRead, _retry_choice, _run_read
from app.api.routes.projects import ensure_writable, get_project_or_404
from app.core.config import settings
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.llm.catalog import ModelSelection
from app.models.project import ProjectAsset
from app.models.workflow import WorkflowRun
from app.services import inception
from app.services.audit import record_audit

router = APIRouter()


class AssetRead(BaseModel):
    id: uuid.UUID
    filename: str
    media_type: str
    size: int
    caption: str
    created_at: datetime
    model_config = {"from_attributes": True}


class InceptionRequest(BaseModel):
    models: ModelSelection | None = None
    from_step: Literal["idea_analyst", "market_researcher", "product_strategist", "experience_designer"] | None = Field(
        default=None, description="Rerun from this agent, reusing the earlier agents' outputs from the latest run")


class FeatureItem(BaseModel):
    title: str = Field(min_length=2, max_length=250)
    description: str = Field(min_length=5, max_length=20000)
    priority: Literal["low", "medium", "high", "critical"] = "medium"


class FeatureRequest(BaseModel):
    items: list[FeatureItem] = Field(default_factory=list, max_length=50, description="Several features at once")
    title: str | None = Field(default=None, min_length=2, max_length=250, description="Or one feature")
    description: str | None = Field(default=None, min_length=5, max_length=20000)
    priority: Literal["low", "medium", "high", "critical"] = "medium"
    target: Literal["idea", "requirement"] = Field(
        default="idea", description="idea: re-analyse the idea with them (from `from_step`); requirement: create the "
                                    "requirement cards now (and analyse them if `analyse`)")
    from_step: Literal["idea_analyst", "market_researcher", "product_strategist", "experience_designer"] | None = None
    analyse: bool = False
    models: ModelSelection | None = None

    def all_items(self) -> list[dict]:
        items = [i.model_dump() for i in self.items]
        if self.title:
            items.append(FeatureItem(title=self.title, description=self.description or "",
                                     priority=self.priority).model_dump())
        if not items:
            raise HTTPException(status_code=422, detail="Add at least one feature")
        return items


class SkipRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=2000)


# --- images ------------------------------------------------------------------------------------------------

@router.post("/projects/{project_id}/assets", response_model=AssetRead, status_code=status.HTTP_201_CREATED)
def upload_asset(project_id: uuid.UUID, file: UploadFile = File(...), caption: str = Form(default="", max_length=2000),
                 db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Attach an image (PNG, JPEG, GIF, WebP) to the project brief: mockups, sketches, benchmark screenshots."""
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    count = db.scalar(select(func.count()).select_from(ProjectAsset).where(ProjectAsset.project_id == project_id))
    if count >= settings.project_max_images:
        raise HTTPException(status_code=409, detail=f"A project can have at most {settings.project_max_images} images")
    limit = settings.project_max_image_mb * 1024 * 1024
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status_code=413, detail=f"Images are limited to {settings.project_max_image_mb} MB")
    media_type = inception.sniff_image(data)
    if media_type is None:
        raise HTTPException(status_code=415, detail="Upload a PNG, JPEG, GIF or WebP image")
    asset = ProjectAsset(project_id=project_id, filename=(file.filename or "image")[:255], media_type=media_type,
                         size=len(data), caption=caption)
    db.add(asset)
    db.flush()
    path = inception.asset_path(asset)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    record_audit(db, actor=user.username, action="project.asset_added", entity_type="project_asset", entity_id=asset.id,
                 project_id=project_id, after={"filename": asset.filename, "caption": caption})
    db.commit()
    return asset


@router.get("/projects/{project_id}/assets", response_model=list[AssetRead])
def list_assets(project_id: uuid.UUID, db: Session = Depends(get_db)):
    get_project_or_404(project_id, db)
    return db.scalars(select(ProjectAsset).where(ProjectAsset.project_id == project_id)
                      .order_by(ProjectAsset.created_at)).all()


def _asset(db: Session, asset_id: uuid.UUID) -> ProjectAsset:
    asset = db.get(ProjectAsset, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="Image not found")
    return asset


@router.get("/project-assets/{asset_id}/file")
def asset_file(asset_id: uuid.UUID, db: Session = Depends(get_db)):
    asset = _asset(db, asset_id)  # raster images only (no SVG), so serving them inline is safe
    return FileResponse(inception.asset_path(asset), media_type=asset.media_type)


@router.delete("/project-assets/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_asset(asset_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    asset = _asset(db, asset_id)
    ensure_writable(get_project_or_404(asset.project_id, db))
    inception.asset_path(asset).unlink(missing_ok=True)
    record_audit(db, actor=user.username, action="project.asset_deleted", entity_type="project_asset", entity_id=asset.id,
                 project_id=asset.project_id, before={"filename": asset.filename})
    db.delete(asset)
    db.commit()


# --- idea analysis ----------------------------------------------------------------------------------------

@router.post("/projects/{project_id}/inception/analyze", response_model=WorkflowRunRead, status_code=status.HTTP_202_ACCEPTED)
def analyze_idea(project_id: uuid.UUID, payload: InceptionRequest | None = None, db: Session = Depends(get_db),
                 user: CurrentUser = Depends(get_current_user)):
    """Run the idea analysis: Idea Analyst -> Market Researcher -> Product Strategist."""
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    models = payload.models if payload else None
    if models:
        models.validate_for([spec.key for spec in INCEPTION_PIPELINE])
    run = inception.start(db, project, user.username, models, from_step=payload.from_step if payload else None)
    return _run_read(db, run, INCEPTION_PIPELINE)


@router.get("/projects/{project_id}/inception")
def idea_analysis(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """The project's idea-analysis status, latest run (agents, models, skills) and results."""
    from app import guide as guide_content

    project = get_project_or_404(project_id, db)
    run = inception.latest_run(db, project_id)
    outputs = run.state_snapshot.get("outputs", {}) if run else {}
    return {"inception_status": project.inception_status, "gate_enabled": settings.inception_gate,
            "latest_run": _run_read(db, run, INCEPTION_PIPELINE) if run else None,
            "outputs": outputs, "internal_matches": run.state_snapshot.get("internal_matches", []) if run else [],
            "contributions": {key: guide_content.contributions(key, out) for key, out in outputs.items()},
            "proposed_brief": inception.proposed_brief(project, run) if run else None,
            "additions": project.additions}


@router.post("/projects/{project_id}/inception/skip")
def skip_idea_analysis(project_id: uuid.UUID, payload: SkipRequest, db: Session = Depends(get_db),
                       user: CurrentUser = Depends(get_current_user)):
    """Skip the idea analysis (for example, an existing product being continued)."""
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    return {"inception_status": inception.skip(db, project, payload.reason, user.username).inception_status}


@router.post("/inception-runs/{run_id}/resume", response_model=WorkflowRunRead, status_code=status.HTTP_202_ACCEPTED)
def resume_idea_analysis(run_id: uuid.UUID, payload: RetryRequest | None = None, db: Session = Depends(get_db),
                         user: CurrentUser = Depends(get_current_user)):
    """Continue a failed or stopped idea analysis, optionally with another model for the agent that stopped."""
    run = db.get(WorkflowRun, run_id)
    if run is None or run.workflow_type != inception.WORKFLOW_TYPE:
        raise HTTPException(status_code=404, detail="Idea analysis run not found")
    ensure_writable(get_project_or_404(run.project_id, db))
    agent_key, choice = _retry_choice(payload, INCEPTION_PIPELINE)
    return _run_read(db, inception.resume(db, run, user.username, agent_key, choice), INCEPTION_PIPELINE)


@router.post("/projects/{project_id}/features", status_code=status.HTTP_201_CREATED)
def add_feature(project_id: uuid.UUID, payload: FeatureRequest, db: Session = Depends(get_db),
                user: CurrentUser = Depends(get_current_user)):
    """Add a feature or requirement from the Idea page: re-analyse the idea with it, or create the requirement card
    (and analyse it with the requirement agents)."""
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    if payload.target == "idea" or payload.analyse:  # it also starts agents
        from app.core.access import require
        require(db, user, project_id, "agents.run")
    if payload.models:
        payload.models.validate_for([s.key for s in (INCEPTION_PIPELINE if payload.target == "idea" else PIPELINE)])
    return inception.add_feature(db, project, user.username, payload.all_items(), payload.target, payload.from_step,
                                 payload.analyse, payload.models)


@router.delete("/projects/{project_id}/features/{addition_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_feature(project_id: uuid.UUID, addition_id: str, db: Session = Depends(get_db),
                   user: CurrentUser = Depends(get_current_user)):
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    inception.remove_feature(db, project, addition_id, user.username)


# --- files and storage ------------------------------------------------------------------------------------

@router.get("/projects/{project_id}/storage")
def project_storage(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """Where this project's inputs and outputs are kept (project folder, database, workspace volume), the files in
    the project folder, and where each agent ran (process, or terminal command, folder and host)."""
    from app.services import project_files
    return project_files.locations(db, get_project_or_404(project_id, db))


@router.post("/projects/{project_id}/storage/sync")
def sync_project_files(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """Rewrite the project folder from the database now (it is also rewritten after every run and decision)."""
    from app.services import project_files
    project = get_project_or_404(project_id, db)
    folder = project_files.sync(db, project)
    if folder is None:
        raise HTTPException(status_code=409, detail="Project files are not set up: mount a folder at PROJECT_FILES_DIR")
    return {"container_path": str(folder), "host_path": project_files.host_path(folder),
            "files": len(project_files.tree(folder))}


@router.get("/projects/{project_id}/storage/file", response_class=PlainTextResponse)
def project_file(project_id: uuid.UUID, path: str, db: Session = Depends(get_db)):
    """One text file from the project folder (a path from the storage tree)."""
    from app.services import project_files
    project = get_project_or_404(project_id, db)
    if not project_files.enabled():
        raise HTTPException(status_code=404, detail="Project files are not set up")
    try:
        return project_files.read(project, path)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="File not found") from None
