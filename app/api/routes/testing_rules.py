"""Testing rules of a project: what its tests must and must not do, by technology, topic and priority."""
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.routes.projects import ensure_writable, get_project_or_404
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.services import testing_rules

router = APIRouter()


class Level(BaseModel):
    level: str = Field(description="basic, important, advanced, professional or legendary")


class NewRule(BaseModel):
    technology: str = Field(default="general", max_length=40)
    category: str = Field(default="", max_length=80)
    tier: str = Field(default="basic")
    text: str = Field(min_length=3, max_length=2000)


class RuleChange(BaseModel):
    tier: str | None = None
    text: str | None = Field(default=None, max_length=2000)
    status: str | None = Field(default=None, description="active, disabled or proposed")


def _project(project_id: uuid.UUID, db: Session, writable: bool = True):
    project = get_project_or_404(project_id, db)
    if writable:
        ensure_writable(project)
    return project


@router.get("/projects/{project_id}/testing-rules")
def view(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """Every testing rule of the project's technologies, which apply at its level, and where each comes from."""
    return testing_rules.view(db, _project(project_id, db, writable=False))


@router.put("/projects/{project_id}/testing-rules/level")
def set_level(project_id: uuid.UUID, payload: Level, db: Session = Depends(get_db),
              user: CurrentUser = Depends(get_current_user)):
    return testing_rules.set_level(db, _project(project_id, db), payload.level, user.username)


@router.post("/projects/{project_id}/testing-rules")
def add(project_id: uuid.UUID, payload: NewRule, db: Session = Depends(get_db),
        user: CurrentUser = Depends(get_current_user)):
    return testing_rules.add(db, _project(project_id, db), payload.technology, payload.category, payload.tier,
                             payload.text, user.username)


@router.patch("/projects/{project_id}/testing-rules/{rule_id}")
def change(project_id: uuid.UUID, rule_id: uuid.UUID, payload: RuleChange, db: Session = Depends(get_db),
           user: CurrentUser = Depends(get_current_user)):
    """A platform rule gets this project's override (the other projects keep it); a project rule changes in place."""
    return testing_rules.change(db, _project(project_id, db), rule_id, user.username, payload.tier, payload.text,
                                payload.status)


@router.delete("/projects/{project_id}/testing-rules/{rule_id}")
def reset(project_id: uuid.UUID, rule_id: uuid.UUID, db: Session = Depends(get_db),
          user: CurrentUser = Depends(get_current_user)):
    """Back to the platform's version of a rule, or delete the project's own rule."""
    return testing_rules.reset(db, _project(project_id, db), rule_id, user.username)
