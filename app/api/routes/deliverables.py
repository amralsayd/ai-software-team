"""Export an analysed requirement as files: OpenAPI, Postman, guides, prototypes, workbooks, diagrams."""
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.deliverable_specs import DELIVERABLE_AGENTS
from app.api.routes.analysis import _requirement
from app.api.routes.projects import ensure_writable, get_project_or_404
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.deliverables import service
from app.deliverables.registry import recommend
from app.llm.catalog import ModelSelection
from app.models.deliverable import Deliverable
from app.models.workflow import WorkflowRun

router = APIRouter()


class DeliverableRead(BaseModel):
    id: uuid.UUID
    type: str
    title: str
    status: str
    files: list[dict]
    notes: list[str]
    error: str | None
    job_run_id: uuid.UUID
    analysis_run_id: uuid.UUID
    created_by: str
    created_at: datetime
    finished_at: datetime | None

    model_config = {"from_attributes": True}


class DeliverablesRequest(BaseModel):
    types: list[str] | None = Field(default=None, description="Deliverable types; omit to generate the recommended ones")
    models: ModelSelection | None = Field(
        default=None, description="Models for the deliverable agents: api_designer, technical_writer, ui_prototyper")


class JobRead(BaseModel):
    job_run_id: uuid.UUID
    status: str
    current_step: str | None
    deliverables: list[DeliverableRead]


def _job_read(db: Session, job: WorkflowRun) -> JobRead:
    items = db.scalars(select(Deliverable).where(Deliverable.job_run_id == job.id).order_by(Deliverable.created_at)).all()
    return JobRead(job_run_id=job.id, status=job.status, current_step=job.current_step,
                   deliverables=[DeliverableRead.model_validate(d) for d in items])


@router.get("/projects/{project_id}/requirements/{requirement_ref}/deliverables/options")
def deliverable_options(project_id: uuid.UUID, requirement_ref: str, lang: str = "en", db: Session = Depends(get_db)):
    """Which deliverables fit this requirement, and why (based on what the analysis contains)."""
    requirement = _requirement(db, project_id, requirement_ref)
    run = service.latest_analysis(db, requirement)
    return {"requirement_key": requirement.key, "analysis_run_id": run.id, "analysis_status": run.status,
            "options": recommend(run.state_snapshot["outputs"], lang)}


@router.post("/projects/{project_id}/requirements/{requirement_ref}/deliverables", response_model=JobRead,
             status_code=status.HTTP_202_ACCEPTED)
def request_deliverables(project_id: uuid.UUID, requirement_ref: str, payload: DeliverablesRequest | None = None,
                         db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Generate files from the latest analysis. Poll `GET /deliverable-jobs/{id}` for progress."""
    ensure_writable(get_project_or_404(project_id, db))
    requirement = _requirement(db, project_id, requirement_ref)
    payload = payload or DeliverablesRequest()
    types = payload.types
    if types is None:
        run = service.latest_analysis(db, requirement)
        types = [o["type"] for o in recommend(run.state_snapshot["outputs"]) if o["recommended"]]
    if not types:
        raise HTTPException(status_code=422, detail="Choose at least one deliverable type")
    if payload.models:
        payload.models.validate_for([a.key for a in DELIVERABLE_AGENTS])
    job, _ = service.start_job(db, requirement, types, payload.models, user.username)
    return _job_read(db, job)


@router.get("/projects/{project_id}/requirements/{requirement_ref}/deliverables", response_model=list[DeliverableRead])
def list_deliverables(project_id: uuid.UUID, requirement_ref: str, db: Session = Depends(get_db)):
    requirement = _requirement(db, project_id, requirement_ref)
    return db.scalars(select(Deliverable).where(Deliverable.requirement_id == requirement.id)
                      .order_by(Deliverable.created_at.desc())).all()


@router.get("/projects/{project_id}/requirements/{requirement_ref}/deliverables/bundle")
def deliverables_bundle(project_id: uuid.UUID, requirement_ref: str, db: Session = Depends(get_db)):
    """ZIP with the newest ready file set of each deliverable type, one folder per type."""
    requirement = _requirement(db, project_id, requirement_ref)
    latest: dict[str, Deliverable] = {}
    for d in db.scalars(select(Deliverable).where(Deliverable.requirement_id == requirement.id,
                                                  Deliverable.status == "ready")
                        .order_by(Deliverable.created_at.desc())).all():
        latest.setdefault(d.type, d)
    if not latest:
        raise HTTPException(status_code=404, detail="No ready deliverables for this requirement")
    entries = [(f"{d.type}/{f['name']}", service.file_path(d, f["name"])) for d in latest.values() for f in d.files]
    return Response(service.zip_files(entries), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{requirement.key}-deliverables.zip"'})


@router.get("/deliverable-jobs/{job_id}", response_model=JobRead)
def get_job(job_id: uuid.UUID, db: Session = Depends(get_db)):
    job = db.get(WorkflowRun, job_id)
    if job is None or job.workflow_type != service.JOB_TYPE:
        raise HTTPException(status_code=404, detail="Deliverables job not found")
    return _job_read(db, job)


def _deliverable(db: Session, deliverable_id: uuid.UUID) -> Deliverable:
    deliverable = db.get(Deliverable, deliverable_id)
    if deliverable is None:
        raise HTTPException(status_code=404, detail="Deliverable not found")
    return deliverable


@router.get("/deliverables/{deliverable_id}", response_model=DeliverableRead)
def get_deliverable(deliverable_id: uuid.UUID, db: Session = Depends(get_db)):
    return _deliverable(db, deliverable_id)


@router.get("/deliverables/{deliverable_id}/files/{name}")
def download_file(deliverable_id: uuid.UUID, name: str, db: Session = Depends(get_db)):
    """Always served as an attachment, so generated HTML/JS never runs on the API's origin."""
    deliverable = _deliverable(db, deliverable_id)
    path = service.file_path(deliverable, name)
    return FileResponse(path, filename=name, content_disposition_type="attachment")


@router.get("/deliverables/{deliverable_id}/download")
def download_zip(deliverable_id: uuid.UUID, db: Session = Depends(get_db)):
    deliverable = _deliverable(db, deliverable_id)
    if deliverable.status != "ready":
        raise HTTPException(status_code=409, detail=f"Deliverable is {deliverable.status}")
    entries = [(f["name"], service.file_path(deliverable, f["name"])) for f in deliverable.files]
    return Response(service.zip_files(entries), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{deliverable.type}-{deliverable.id}.zip"'})
