"""Developer agents: run a task, run the sprint, inspect executions."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes.projects import ensure_writable, get_project_or_404
from app.api.routes.sprints import _sprint, _task
from app.core.config import settings
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.llm.catalog import ModelSelection
from app.models.backlog import Bug, Task, TaskExecution
from app.services import execution, quality

router = APIRouter()


class RunRequest(BaseModel):
    models: ModelSelection | None = None


def _validated(payload: RunRequest | None) -> ModelSelection | None:
    if payload and payload.models:
        payload.models.validate_for(["backend_developer", "frontend_developer"])
        return payload.models
    return None


@router.get("/execution/settings")
def execution_settings():
    """Where agents' code runs, for the UI."""
    return {"backend": settings.execution_backend, "max_attempts": settings.dev_max_attempts,
            "timeout_seconds": settings.sandbox_timeout_seconds, "auto_quality": settings.auto_quality,
            "max_failed_rounds": settings.qa_max_failed_rounds}


@router.post("/projects/{project_id}/tasks/{task_key}/run-agent", status_code=status.HTTP_202_ACCEPTED)
def run_agent_on_task(project_id: uuid.UUID, task_key: str, payload: RunRequest | None = None,
                      db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """The task's developer agent implements it in its own worktree, runs the tests and sends it to code review."""
    ensure_writable(get_project_or_404(project_id, db))
    task = _task(db, project_id, task_key)
    return execution.summary(db, execution.start(db, task, user.username, _validated(payload)))


@router.post("/sprints/{sprint_id}/run-agents", status_code=status.HTTP_202_ACCEPTED)
def run_sprint_agents(sprint_id: uuid.UUID, payload: RunRequest | None = None, db: Session = Depends(get_db),
                      user: CurrentUser = Depends(get_current_user)):
    """Every ready, unblocked development task of the active sprint goes to its agent."""
    sprint = _sprint(db, sprint_id)
    ensure_writable(get_project_or_404(sprint.project_id, db))
    return execution.start_sprint_agents(db, sprint, user.username, _validated(payload))


@router.get("/projects/{project_id}/tasks/{task_key}/executions")
def task_executions(project_id: uuid.UUID, task_key: str, db: Session = Depends(get_db)):
    task = _task(db, project_id, task_key)
    items = db.scalars(select(TaskExecution).where(TaskExecution.task_id == task.id)
                       .order_by(TaskExecution.created_at.desc())).all()
    return [execution.summary(db, e) for e in items]


@router.get("/executions/{execution_id}")
def get_execution(execution_id: uuid.UUID, db: Session = Depends(get_db)):
    item = db.get(TaskExecution, execution_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    return execution.summary(db, item, full=True)


@router.post("/projects/{project_id}/tasks/{task_key}/review", status_code=status.HTTP_202_ACCEPTED)
def review_task(project_id: uuid.UUID, task_key: str, db: Session = Depends(get_db),
                user: CurrentUser = Depends(get_current_user)):
    """Code and security review of the task's latest change (runs by itself after a developer agent)."""
    ensure_writable(get_project_or_404(project_id, db))
    task = _task(db, project_id, task_key)
    quality.start_review(db, task, user.username)
    return quality.task_quality(db, task, full=False)


@router.post("/projects/{project_id}/tasks/{task_key}/test", status_code=status.HTTP_202_ACCEPTED)
def test_task(project_id: uuid.UUID, task_key: str, db: Session = Depends(get_db),
              user: CurrentUser = Depends(get_current_user)):
    """The Tester's independent tests (written once, re-run after each fix)."""
    ensure_writable(get_project_or_404(project_id, db))
    task = _task(db, project_id, task_key)
    quality.start_test(db, task, user.username)
    return quality.task_quality(db, task, full=False)


@router.get("/projects/{project_id}/tasks/{task_key}/quality")
def task_quality(project_id: uuid.UUID, task_key: str, db: Session = Depends(get_db)):
    return quality.task_quality(db, _task(db, project_id, task_key))


@router.get("/projects/{project_id}/bugs")
def project_bugs(project_id: uuid.UUID, status_: str | None = Query(default=None, alias="status"),
                 db: Session = Depends(get_db)):
    get_project_or_404(project_id, db)
    statement = select(Bug, Task.key).join(Task, Task.id == Bug.task_id).where(Bug.project_id == project_id)
    if status_:
        statement = statement.where(Bug.status == status_)
    rows = db.execute(statement.order_by(Bug.created_at.desc())).all()
    return [quality.bug_dict(bug, key) for bug, key in rows]


@router.post("/executions/{execution_id}/stop")
def stop_execution(execution_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Stop a developer agent at work; the task stays in progress (run it again, or let the sprint run resume it)."""
    from app.models.backlog import TaskExecution
    item = db.get(TaskExecution, execution_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    execution.stop(db, item, user.username)
    db.refresh(item)
    return execution.summary(db, item)
