"""Delivery plans: the Requirements Learner and the Delivery Planner order analysed requirements into phases."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agents.plan_specs import PLAN_PIPELINE
from app.api.routes.analysis import RetryRequest, WorkflowRunRead, _retry_choice, _run_read
from app.api.routes.projects import ensure_writable, get_project_or_404
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.llm.catalog import ModelSelection
from app.models.delivery import DeliveryPhase
from app.models.workflow import WorkflowRun
from app.services import delivery

router = APIRouter()


class PlanRequest(BaseModel):
    models: ModelSelection | None = None
    feedback: str | None = Field(default=None, max_length=10000, description="What the planners should take into account")
    sprint_capacity: int | None = Field(default=None, ge=1, le=500,
                                        description="Points per suggested sprint (default: the last velocity, else 20)")


@router.get("/projects/{project_id}/delivery-plan")
def delivery_plan(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """The requirement cards, the approved plan with its phases and progress, and the latest planning run."""
    project = get_project_or_404(project_id, db)
    delivery.refresh_phases(db, project.id)
    cards = delivery.requirement_cards(db, project)
    by_key = {c["key"]: c for c in cards}
    run = delivery.latest_run(db, project.id)
    proposed = delivery._plan_of(db, run) if run else None
    return {"requirements": cards, "sprint_capacity": delivery.sprint_capacity(db, project.id), "current": delivery.plan_read(db, delivery.current_plan(db, project.id), by_key),
            "latest_run": _run_read(db, run, PLAN_PIPELINE) if run else None,
            "latest_plan": delivery.plan_read(db, proposed, by_key)}


@router.post("/projects/{project_id}/delivery-plan/generate", response_model=WorkflowRunRead,
             status_code=status.HTTP_202_ACCEPTED)
def generate_plan(project_id: uuid.UUID, payload: PlanRequest | None = None, db: Session = Depends(get_db),
                  user: CurrentUser = Depends(get_current_user)):
    """Run the Requirements Learner and the Delivery Planner on the analysed requirements."""
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    models = payload.models if payload else None
    if models:
        models.validate_for([spec.key for spec in PLAN_PIPELINE])
    run = delivery.generate(db, project, user.username, models, payload.feedback if payload else None,
                            capacity=payload.sprint_capacity if payload else None)
    return _run_read(db, run, PLAN_PIPELINE)


@router.post("/delivery-runs/{run_id}/resume", response_model=WorkflowRunRead, status_code=status.HTTP_202_ACCEPTED)
def resume_plan(run_id: uuid.UUID, payload: RetryRequest | None = None, db: Session = Depends(get_db),
                user: CurrentUser = Depends(get_current_user)):
    """Continue a failed or stopped planning run, optionally with another model for the agent that stopped."""
    run = db.get(WorkflowRun, run_id)
    if run is None or run.workflow_type != delivery.WORKFLOW_TYPE:
        raise HTTPException(status_code=404, detail="Planning run not found")
    ensure_writable(get_project_or_404(run.project_id, db))
    agent_key, choice = _retry_choice(payload, PLAN_PIPELINE)
    return _run_read(db, delivery.resume(db, run, user.username, agent_key, choice), PLAN_PIPELINE)


class CustomPhaseRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    goal: str = Field(default="", max_length=4000)
    epic_keys: list[str] = Field(min_length=1, max_length=200)
    exit_criteria: list[str] = Field(default_factory=list, max_length=30)
    position: str = Field(default="last", pattern="^(last|next)$", description="last, or next (before the other open phases)")


@router.post("/projects/{project_id}/delivery-phases/custom", status_code=status.HTTP_201_CREATED)
def create_custom_phase(project_id: uuid.UUID, payload: CustomPhaseRequest, db: Session = Depends(get_db),
                        user: CurrentUser = Depends(get_current_user)):
    """A delivery phase you make from chosen epics, with suggested sprints (added to the approved plan, or a new one)."""
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    phase = delivery.add_custom_phase(db, project, user.username, payload.name, payload.goal, payload.epic_keys,
                                      payload.exit_criteria, payload.position)
    return {"key": phase.key, "name": phase.name, "epic_keys": phase.epic_keys, "status": phase.status,
            "sprint_suggestions": phase.sprint_suggestions}


@router.post("/projects/{project_id}/delivery-phases/{phase_key}/complete")
def complete_phase(project_id: uuid.UUID, phase_key: str, db: Session = Depends(get_db),
                   user: CurrentUser = Depends(get_current_user)):
    """Mark the active phase done (it also finishes on its own once every task of its requirements is done)."""
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    plan = delivery.current_plan(db, project.id)
    phase = next((p for p in delivery.phases_of(db, plan) if p.key == phase_key.upper()), None)
    if phase is None:
        raise HTTPException(status_code=404, detail="Phase not found in the approved plan")
    nxt = delivery.complete_phase(db, phase, user.username)
    return {"completed": phase.key, "active": nxt.key if nxt else None}


@router.post("/projects/{project_id}/delivery-phases/{phase_key}/suggestions/{index}/sprint", status_code=status.HTTP_201_CREATED)
def sprint_from_suggestion(project_id: uuid.UUID, phase_key: str, index: int, db: Session = Depends(get_db),
                           user: CurrentUser = Depends(get_current_user)):
    """Propose a sprint from the Delivery Planner's suggestion (index from 0); approve it like any sprint plan."""
    from app.services import sprints as sprint_service
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    plan = delivery.current_plan(db, project.id)
    phase = next((p for p in delivery.phases_of(db, plan) if p.key == phase_key.upper()), None)
    if phase is None:
        raise HTTPException(status_code=404, detail="Phase not found in the approved plan")
    if phase.status == "done":
        raise HTTPException(status_code=409, detail="This phase is done")
    sprint = sprint_service.from_suggestion(db, project, phase, index, user.username)
    return sprint_service.summary(db, sprint)
