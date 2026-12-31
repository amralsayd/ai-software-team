"""UX across the cycle: requirement edits and their UX impact, UX re-analysis, review screenshots."""
import re
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes.projects import ensure_writable, get_project_or_404
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.llm.catalog import ModelSelection
from app.models.backlog import RequirementChange, TaskReview
from app.models.project import Requirement
from app.services import ux_review
from app.services.audit import record_audit
from app.ux import screenshots

router = APIRouter()


class RequirementUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=250)
    description: str | None = Field(default=None, min_length=5, max_length=50000)
    priority: Literal["low", "medium", "high", "critical"] | None = None


class ReanalyzeRequest(BaseModel):
    models: ModelSelection | None = None


def _requirement(db: Session, project_id: uuid.UUID, ref: str) -> Requirement:
    item = db.scalar(select(Requirement).where(Requirement.project_id == project_id, Requirement.key == ref.upper()))
    if item is None:
        raise HTTPException(status_code=404, detail="Requirement not found")
    return item


def _change(db: Session, change_id: uuid.UUID) -> RequirementChange:
    change = db.get(RequirementChange, change_id)
    if change is None:
        raise HTTPException(status_code=404, detail="Change not found")
    return change


@router.patch("/projects/{project_id}/requirements/{requirement_ref}")
def update_requirement(project_id: uuid.UUID, requirement_ref: str, payload: RequirementUpdate,
                       db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Edit a requirement. If it was already analysed and approved, the change and its UX impact are recorded."""
    ensure_writable(get_project_or_404(project_id, db))
    requirement = _requirement(db, project_id, requirement_ref)
    if requirement.analysis_status in ("analyzing", "awaiting_approval"):
        raise HTTPException(status_code=409, detail="The requirement is being analysed; decide on the analysis first")
    before = {"title": requirement.title, "description": requirement.description, "priority": requirement.priority}
    for field, value in payload.model_dump(exclude_none=True).items():
        setattr(requirement, field, value)
    db.flush()
    change = ux_review.record_change(db, requirement, before, user.username)
    if change is None:
        record_audit(db, actor=user.username, action="requirement.updated", entity_type="requirement",
                     entity_id=requirement.id, project_id=project_id, before=before,
                     after={"title": requirement.title, "description": requirement.description,
                            "priority": requirement.priority})
    db.commit()
    return {"requirement": {"key": requirement.key, "title": requirement.title, "description": requirement.description,
                            "priority": requirement.priority, "analysis_status": requirement.analysis_status},
            "change": ux_review.change_view(db, change) if change else None}


@router.get("/projects/{project_id}/requirements/{requirement_ref}/changes")
def requirement_changes(project_id: uuid.UUID, requirement_ref: str, db: Session = Depends(get_db)):
    requirement = _requirement(db, project_id, requirement_ref)
    items = db.scalars(select(RequirementChange).where(RequirementChange.requirement_id == requirement.id)
                       .order_by(RequirementChange.created_at.desc())).all()
    return [ux_review.change_view(db, c) for c in items]


@router.get("/requirement-changes/{change_id}")
def get_change(change_id: uuid.UUID, db: Session = Depends(get_db)):
    return ux_review.change_view(db, _change(db, change_id))


@router.post("/requirement-changes/{change_id}/reanalyze-ux", status_code=status.HTTP_202_ACCEPTED)
def reanalyze_ux(change_id: uuid.UUID, payload: ReanalyzeRequest | None = None, db: Session = Depends(get_db),
                 user: CurrentUser = Depends(get_current_user)):
    """The UX Designer revises the affected stories' UX specs; you approve before they change (UX_UPDATE)."""
    change = _change(db, change_id)
    ensure_writable(get_project_or_404(change.project_id, db))
    models = payload.models if payload else None
    if models:
        models.validate_for(["ux_designer"])
    return ux_review.change_view(db, ux_review.start_reanalysis(db, change, user.username, models))


@router.post("/requirement-changes/{change_id}/dismiss")
def dismiss_change(change_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """The edit does not affect the UX: keep the specs as they are."""
    change = _change(db, change_id)
    if change.status not in ("open", "failed"):
        raise HTTPException(status_code=409, detail=f"This change is {change.status}")
    from app.models.backlog import UxSpec, UserStory
    for story in change.impact.get("direct", []):
        ux = db.scalar(select(UxSpec).join(UserStory, UserStory.id == UxSpec.story_id).where(
            UserStory.project_id == change.project_id, UserStory.key == story["key"]))
        if ux:
            ux.status = "current"
    change.status = "dismissed"
    record_audit(db, actor=user.username, action="requirement_change.dismissed", entity_type="requirement",
                 entity_id=change.requirement_id, project_id=change.project_id)
    db.commit()
    return ux_review.change_view(db, change)


@router.get("/ux-reviews/{review_id}/screenshots/{name}")
def review_screenshot(review_id: uuid.UUID, name: str, db: Session = Depends(get_db)):
    review = db.get(TaskReview, review_id)
    if review is None or not re.fullmatch(r"[\w.-]+\.png", name) or ".." in name:
        raise HTTPException(status_code=404, detail="Screenshot not found")
    path = screenshots.storage_dir(review.id) / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Screenshot not found")
    return FileResponse(path, media_type="image/png", headers={"Content-Security-Policy": "default-src 'none'"})
