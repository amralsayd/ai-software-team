"""Sprints, the board, and task transitions."""
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes.projects import ensure_writable, get_project_or_404
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.llm.catalog import ModelSelection
from app.models.backlog import Sprint, Task, TaskEvent, TaskExecution
from app.models.workflow import WorkflowRun
from app.services import provenance, sprints, task_flow

router = APIRouter()
DEV_AGENT_KEYS = {"backend": "backend_developer", "frontend": "frontend_developer", "ux": "frontend_developer"}
BOARD_COLUMNS = ["ready", "in_progress", "code_review", "ready_for_testing", "testing", "bug_reported", "blocked",
                 "human_review", "done", "cancelled"]


class PlanRequest(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    capacity_points: int = Field(default=20, ge=1, le=500)
    length_days: int = Field(default=10, ge=1, le=60)
    models: ModelSelection | None = None


class DecisionRequest(BaseModel):
    action: Literal["accept", "send_back", "backlog", "cancel", "reopen"]
    note: str = Field(default="", max_length=10000)
    include_latest: bool = False
    assignee: str | None = Field(default=None, max_length=120)


class TransitionRequest(BaseModel):
    to: str
    note: str = Field(default="", max_length=10000)
    assignee: str | None = Field(default=None, max_length=120)
    evidence: dict | None = None


def _sprint(db: Session, sprint_id: uuid.UUID) -> Sprint:
    sprint = db.get(Sprint, sprint_id)
    if sprint is None:
        raise HTTPException(status_code=404, detail="Sprint not found")
    return sprint


def _task(db: Session, project_id: uuid.UUID, key: str) -> Task:
    task = db.scalar(select(Task).where(Task.project_id == project_id, Task.key == key.upper()))
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


def task_card(db: Session, task: Task) -> dict:
    from app.services import execution as execution_service
    prov = provenance.lookup(db, [task.source_agent_run_id]).get(task.source_agent_run_id)
    return {"key": task.key, "title": task.title, "type": task.type, "points": task.estimate_points, "status": task.status,
            "assignee": task.assignee, "story": task.story.key, "story_title": task.story.title,
            "sprint_id": task.sprint_id, "reason": task.status_reason,
            "blocked_by": [t.key for t in task_flow.blocked_by(db, task)], "allowed": task_flow.allowed(task),
            "produced_by": prov, "agent": (spec.key if (spec := execution_service.agent_for(task)) else None),
            "sprint_agent": (run.key if (run := execution_service.agent_for(task, fallback=True)) else None),
            "agent_choice": task.agent_choice or {}, "execution": _latest_execution(db, task),
            "quality": _quality(db, task), "part": _part(db, task), "decision": _decision(db, task),
            "claude_code": _claude_code(task)}


def _claude_code(task: Task) -> dict | None:
    from app.services import claude_code
    return claude_code.view(task)


def _decision(db: Session, task: Task) -> dict | None:
    from app.services import decisions
    return decisions.view(db, task)


def _part(db: Session, task: Task) -> dict | None:
    from app.models.project import Project
    from app.services import code_parts
    return code_parts.task_part_view(db.get(Project, task.project_id), task)


def _quality(db: Session, task: Task) -> dict:
    from app.services.quality import task_quality
    q = task_quality(db, task, full=False)
    review = {r["agent_key"]: r["status"] for r in reversed(q["reviews"])}
    test = q["test_runs"][0] if q["test_runs"] else None
    return {"review": review, "test": test and {"id": test["id"], "status": test["status"], "retest": test["retest"]},
            "open_bugs": q["open_bugs"], "bugs": [b["key"] for b in q["bugs"]], "failed_rounds": q["failed_rounds"],
            "max_failed_rounds": q["max_failed_rounds"]}


def _latest_execution(db: Session, task: Task) -> dict | None:
    item = db.scalar(task_flow.this_cycle(select(TaskExecution).where(TaskExecution.task_id == task.id),
                                          TaskExecution.created_at, db, task).order_by(TaskExecution.created_at.desc()))
    return {"id": item.id, "status": item.status, "agent_key": item.agent_key, "tests_passed": item.tests_passed,
            "attempts": item.attempts, "commit": item.commit_sha} if item else None


@router.get("/projects/{project_id}/sprints")
def list_sprints(project_id: uuid.UUID, db: Session = Depends(get_db)):
    get_project_or_404(project_id, db)
    items = db.scalars(select(Sprint).where(Sprint.project_id == project_id).order_by(Sprint.created_at.desc())).all()
    return {"sprints": [sprints.summary(db, s) for s in items],
            "candidates": [task_card(db, t) for t in sprints.candidates(db, project_id)],
            "velocity": sprints.velocity(db, project_id)}


@router.post("/projects/{project_id}/sprints/plan", status_code=status.HTTP_202_ACCEPTED)
def plan_sprint(project_id: uuid.UUID, payload: PlanRequest | None = None, db: Session = Depends(get_db),
                user: CurrentUser = Depends(get_current_user)):
    """The Scrum Master proposes the next sprint from the approved backlog; you approve it."""
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    payload = payload or PlanRequest()
    if payload.models:
        payload.models.validate_for(["scrum_master"])
    sprint = sprints.plan(db, project, user.username, payload.name, payload.capacity_points, payload.length_days,
                          payload.models)
    return sprints.summary(db, sprint)


class CustomSprintRequest(BaseModel):
    name: str = Field(default="", max_length=200)
    goal: str = Field(default="", max_length=4000)
    epic_keys: list[str] = Field(default_factory=list, max_length=200, description="Every open task of these epics")
    story_keys: list[str] = Field(default_factory=list, max_length=500, description="Every open task of these stories")
    task_keys: list[str] = Field(default_factory=list, max_length=1000)
    length_days: int = Field(default=14, ge=1, le=60)
    capacity_points: int | None = Field(default=None, ge=1, le=1000, description="Defaults to the chosen tasks' points")


@router.post("/projects/{project_id}/sprints/custom", status_code=status.HTTP_201_CREATED)
def create_custom_sprint(project_id: uuid.UUID, payload: CustomSprintRequest, db: Session = Depends(get_db),
                         user: CurrentUser = Depends(get_current_user)):
    """A sprint you build from chosen epics, stories and tasks (their tasks waiting in the backlog). It is approved at
    once and its tasks move to ready."""
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    sprint, result = sprints.create_custom(db, project, user.username, payload.name, payload.goal, payload.epic_keys,
                                           payload.story_keys, payload.task_keys, payload.length_days,
                                           payload.capacity_points)
    return {**sprints.summary(db, sprint), **result}


# --- running the sprint with the agents -------------------------------------------------------------------------

SPRINT_AGENTS = ["backend_developer", "frontend_developer", "code_reviewer", "security_reviewer", "ux_reviewer", "tester"]


class SprintRunRequest(BaseModel):
    models: ModelSelection | None = Field(default=None, description="Models for every agent on the sprint's tasks: "
                                                                    "developers, reviewers and the Tester (a task's own "
                                                                    "choice on its card wins); saved with the sprint")
    make_version: bool = Field(default=True, description="Make a new version of the project when every task is done")
    parallel: bool = Field(default=False, description="Independent cards at the same time; else one card at a time")
    pause_each: bool = Field(default=False, description="Pause after every finished card (resume for the next)")
    only: list[str] | None = Field(default=None, max_length=200, description="Run just these cards")


def _run_state(db: Session, sprint: Sprint) -> dict:
    from app.services import sprint_run
    return {"run": sprint_run.summary(db, sprint_run.latest(db, sprint)), "plan": sprint_run.plan_view(db, sprint),
            "sprint": {"id": sprint.id, "key": sprint.key, "status": sprint.status, "models": sprint.models or {}}}


@router.get("/sprints/{sprint_id}/run")
def sprint_run_state(sprint_id: uuid.UUID, db: Session = Depends(get_db)):
    """The sprint's run (status, what it waits for) and the order the tasks are taken in."""
    return _run_state(db, _sprint(db, sprint_id))


@router.post("/sprints/{sprint_id}/run", status_code=status.HTTP_202_ACCEPTED)
def run_sprint(sprint_id: uuid.UUID, payload: SprintRunRequest | None = None, db: Session = Depends(get_db),
               user: CurrentUser = Depends(get_current_user)):
    """Run the sprint with the agents: tasks in dependency order through development, review and testing."""
    from app.services import sprint_run
    sprint = _sprint(db, sprint_id)
    ensure_writable(get_project_or_404(sprint.project_id, db))
    payload = payload or SprintRunRequest()
    if payload.models:
        payload.models.validate_for(SPRINT_AGENTS)
    sprint_run.start(db, sprint, user.username, payload.models, payload.make_version, payload.parallel,
                     payload.pause_each, payload.only)
    return _run_state(db, sprint)


@router.post("/sprints/{sprint_id}/run/stop")
def stop_sprint_run(sprint_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    from app.services import sprint_run
    sprint = _sprint(db, sprint_id)
    run = sprint_run.latest(db, sprint)
    if run is None:
        raise HTTPException(status_code=404, detail="The sprint has not run")
    sprint_run.stop(db, run, user.username)
    return _run_state(db, sprint)


@router.post("/sprints/{sprint_id}/run/resume", status_code=status.HTTP_202_ACCEPTED)
def resume_sprint_run(sprint_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    from app.services import sprint_run
    sprint = _sprint(db, sprint_id)
    run = sprint_run.latest(db, sprint)
    if run is None:
        raise HTTPException(status_code=404, detail="The sprint has not run")
    sprint_run.resume(db, run, user.username)
    return _run_state(db, sprint)


@router.post("/sprints/{sprint_id}/restart")
def restart_sprint(sprint_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """From scratch: every task back to ready, its branches removed, the sprint's code reset to the base branch."""
    from app.services import sprint_run
    sprint = _sprint(db, sprint_id)
    ensure_writable(get_project_or_404(sprint.project_id, db))
    result = sprint_run.restart(db, sprint, user.username)
    return {**_run_state(db, sprint), **result}


@router.delete("/sprints/{sprint_id}")
def delete_sprint(sprint_id: uuid.UUID, force: bool = False, db: Session = Depends(get_db),
                  user: CurrentUser = Depends(get_current_user)):
    """Delete a sprint: its tasks that are not done go back to the backlog and its branches are removed. Done tasks
    whose code is in no version yet would lose it: refused unless force=true (they go back to the backlog too)."""
    sprint = _sprint(db, sprint_id)
    ensure_writable(get_project_or_404(sprint.project_id, db))
    return sprints.delete(db, sprint, user.username, force)


class TaskAgentRequest(BaseModel):
    agent: str | None = Field(default=None, description="backend_developer or frontend_developer; empty for the task "
                                                        "type's own agent")
    provider: str | None = None
    model: str | None = None
    effort: str | None = None


@router.get("/projects/{project_id}/tasks/{task_key}/claude-prompt")
def task_claude_prompt(project_id: uuid.UUID, task_key: str, db: Session = Depends(get_db)):
    """A prompt to do the task yourself with Claude Code in the project folder, and the command that opens it there."""
    from app.services import claude_prompt
    get_project_or_404(project_id, db)
    return claude_prompt.for_task(db, _task(db, project_id, task_key))


class ClaudeCodeTake(BaseModel):
    trust: bool = False


@router.post("/projects/{project_id}/tasks/{task_key}/claude-code/take")
def take_to_claude_code(project_id: uuid.UUID, task_key: str, payload: ClaudeCodeTake, db: Session = Depends(get_db),
                        user: CurrentUser = Depends(get_current_user)):
    """You do the task with Claude Code: the card is In progress for claude-code (agents leave it); its report moves it."""
    from app.services import claude_code
    ensure_writable(get_project_or_404(project_id, db))
    task = _task(db, project_id, task_key)
    claude_code.take(db, task, user.username, payload.trust)
    return task_card(db, task)


@router.post("/projects/{project_id}/tasks/{task_key}/claude-code/give-back")
def give_back_from_claude_code(project_id: uuid.UUID, task_key: str, db: Session = Depends(get_db),
                               user: CurrentUser = Depends(get_current_user)):
    from app.services import claude_code
    ensure_writable(get_project_or_404(project_id, db))
    task = _task(db, project_id, task_key)
    claude_code.give_back(db, task, user.username)
    return task_card(db, task)


@router.post("/projects/{project_id}/tasks/{task_key}/claude-code/review-found")
def review_claude_code_work(project_id: uuid.UUID, task_key: str, db: Session = Depends(get_db),
                            user: CurrentUser = Depends(get_current_user)):
    """Claude Code's commit was found on develop without a report: send it to review."""
    from app.services import claude_code
    ensure_writable(get_project_or_404(project_id, db))
    task = _task(db, project_id, task_key)
    result = claude_code.review_found(db, task, user.username)
    db.refresh(task)
    return {**task_card(db, task), "result": result}


@router.post("/projects/{project_id}/claude-code/check")
def check_claude_code_reports(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """Read the project's Claude Code reports now (the platform also does it every few seconds)."""
    from app.services import claude_code
    return {"processed": claude_code.check_project(db, get_project_or_404(project_id, db))}


@router.get("/sprints/{sprint_id}/claude-prompt")
def sprint_claude_prompt(sprint_id: uuid.UUID, db: Session = Depends(get_db)):
    """A prompt to do the sprint's remaining tasks yourself with Claude Code, in dependency order."""
    from app.services import claude_prompt
    return claude_prompt.for_sprint(db, _sprint(db, sprint_id))


class TaskPartRequest(BaseModel):
    part: str = Field(max_length=40)


@router.put("/projects/{project_id}/tasks/{task_key}/part")
def set_task_part(project_id: uuid.UUID, payload: TaskPartRequest, task_key: str, db: Session = Depends(get_db),
                  user: CurrentUser = Depends(get_current_user)):
    """The sub-project the task works in (its branch is made in that part's repository)."""
    from app.services import code_parts
    from app.services.audit import record_audit
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    task = _task(db, project_id, task_key)
    names = [p["name"] for p in code_parts.parts(project)]
    if payload.part not in names:
        raise HTTPException(status_code=422, detail=f"part must be one of {', '.join(names)}")
    current = code_parts.part_named(project, task.part)["name"]
    if payload.part != current and code_parts.code(project, current).task_path(task.key).exists():
        raise HTTPException(status_code=409, detail=f"{task.key} already has code in {current}; its part cannot change")
    task.part = None if payload.part == names[0] else payload.part
    record_audit(db, actor=user.username, action="task.part", entity_type="task", entity_id=task.id,
                 project_id=project_id, after={"part": payload.part})
    db.commit()
    return {"task": task.key, "part": code_parts.task_part_view(project, task)}


@router.put("/projects/{project_id}/tasks/{task_key}/agent")
def assign_task_agent(project_id: uuid.UUID, task_key: str, payload: TaskAgentRequest, db: Session = Depends(get_db),
                      user: CurrentUser = Depends(get_current_user)):
    """Who implements the task: a developer agent and/or a model (empty values go back to the defaults)."""
    from app.agents.dev_specs import DEV_AGENT_SPECS
    from app.llm.catalog import ModelChoice, validate_choice
    from app.services import execution
    from app.services.audit import record_audit
    ensure_writable(get_project_or_404(project_id, db))
    task = _task(db, project_id, task_key)
    keys = [s.key for s in DEV_AGENT_SPECS]
    if payload.agent and payload.agent not in keys:
        raise HTTPException(status_code=422, detail=f"agent must be one of {', '.join(keys)}")
    choice = {"agent": payload.agent or None}
    if payload.provider and payload.model:
        model = ModelChoice(provider=payload.provider, model=payload.model, effort=payload.effort or None)
        validate_choice(model, "model")
        choice.update(provider=model.provider, model=model.model, effort=model.effort)
    task.agent_choice = {k: v for k, v in choice.items() if v}
    record_audit(db, actor=user.username, action="task.agent_assigned", entity_type="task", entity_id=task.id,
                 project_id=project_id, after=task.agent_choice)
    db.commit()
    spec = execution.agent_for(task, fallback=True)
    return {"task": task.key, "agent_choice": task.agent_choice, "agent": spec.key if spec else None,
            "agent_label": spec.display_name if spec else None}


@router.get("/sprints/{sprint_id}")
def get_sprint(sprint_id: uuid.UUID, db: Session = Depends(get_db)):
    return sprints.summary(db, _sprint(db, sprint_id))


@router.post("/sprints/{sprint_id}/replan", status_code=status.HTTP_202_ACCEPTED)
def replan_sprint(sprint_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Run the planning again after it failed."""
    sprint = _sprint(db, sprint_id)
    run = db.get(WorkflowRun, sprint.workflow_run_id) if sprint.workflow_run_id else None
    if sprint.status != "planning" or (run is not None and run.status != "failed"):
        raise HTTPException(status_code=409, detail="Only a sprint whose planning failed can be re-planned")
    project = get_project_or_404(sprint.project_id, db)
    sprints.plan(db, project, user.username, None, sprint.capacity_points, sprint.length_days,
                 ModelSelection.model_validate(run.state_snapshot.get("models") or {}) if run else None, sprint=sprint)
    return sprints.summary(db, sprint)


@router.post("/sprints/{sprint_id}/start")
def start_sprint(sprint_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    sprint = _sprint(db, sprint_id)
    ensure_writable(get_project_or_404(sprint.project_id, db))
    return sprints.summary(db, sprints.start(db, sprint, user.username))


@router.post("/sprints/{sprint_id}/complete")
def complete_sprint(sprint_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Close the sprint; unfinished tasks return to the backlog."""
    sprint = _sprint(db, sprint_id)
    ensure_writable(get_project_or_404(sprint.project_id, db))
    sprint, returned = sprints.complete(db, sprint, user.username)
    return {**sprints.summary(db, sprint), "returned_to_backlog": returned}


@router.get("/projects/{project_id}/board")
def board(project_id: uuid.UUID, sprint: str | None = None, db: Session = Depends(get_db)):
    """Tasks of a sprint (default: the active one, else the latest approved) by status."""
    get_project_or_404(project_id, db)
    statement = select(Sprint).where(Sprint.project_id == project_id)
    if sprint:
        current = db.scalar(statement.where(Sprint.key == sprint.upper()))
    else:
        current = db.scalar(statement.where(Sprint.status == "active")) or db.scalar(
            statement.where(Sprint.status == "approved").order_by(Sprint.created_at.desc()))
    if current is None:
        return {"sprint": None, "columns": []}
    tasks = db.scalars(select(Task).where(Task.sprint_id == current.id).order_by(Task.key)).all()
    return {"sprint": sprints.summary(db, current),
            "columns": [{"status": c, "tasks": [task_card(db, t) for t in tasks if t.status == c]} for c in BOARD_COLUMNS]}


@router.post("/projects/{project_id}/tasks/{task_key}/transition")
def move_task(project_id: uuid.UUID, task_key: str, payload: TransitionRequest, db: Session = Depends(get_db),
              user: CurrentUser = Depends(get_current_user)):
    """Move a task. The state machine checks the Definition of Ready and the Definition of Done."""
    ensure_writable(get_project_or_404(project_id, db))
    task = _task(db, project_id, task_key)
    task_flow.transition(db, task, task_flow.Move(payload.to, payload.note, payload.assignee, payload.evidence), user.username)
    return task_card(db, task)


@router.post("/projects/{project_id}/tasks/{task_key}/decision")
def decide_task(project_id: uuid.UUID, task_key: str, payload: DecisionRequest, db: Session = Depends(get_db),
                user: CurrentUser = Depends(get_current_user)):
    """A person's decision on a task in human review: accept it as it is, send it back to the developer, back to the
    backlog, or cancel it. A sprint run waiting for a person goes on by itself."""
    from app.services import decisions
    ensure_writable(get_project_or_404(project_id, db))
    task = _task(db, project_id, task_key)
    result = decisions.decide(db, task, payload.action, payload.note, user.username, payload.include_latest,
                              payload.assignee)
    db.refresh(task)
    return {**task_card(db, task), **result}


@router.get("/projects/{project_id}/tasks/{task_key}/events")
def task_events(project_id: uuid.UUID, task_key: str, db: Session = Depends(get_db)):
    task = _task(db, project_id, task_key)
    events = db.scalars(select(TaskEvent).where(TaskEvent.task_id == task.id).order_by(TaskEvent.created_at)).all()
    return [{"from": e.from_status, "to": e.to_status, "actor": e.actor, "note": e.note, "evidence": e.evidence,
             "at": e.created_at} for e in events]
