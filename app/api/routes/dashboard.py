"""The dashboard: overview, approvals inbox, live activity (server-sent events), usage report, task details,
effective settings."""
import asyncio
import json
import time
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.routes.projects import get_project_or_404
from app.api.routes.sprints import _task, task_card
from app.core.access import accessible_project_ids, permissions_for
from app.core.config import settings
from app.core.security import CurrentUser, get_current_user
from app.db.session import SessionLocal, get_db
from app.models.agent import AgentRun
from app.models.audit import AuditLog
from app.models.backlog import Bug, Sprint, Task, TaskDependency, TaskEvent, TaskExecution
from app.models.credential import RepositoryCredential
from app.models.project import Project, Requirement
from app.models.workflow import Approval, WorkflowRun
from app.services import execution, provenance, quality

router = APIRouter()
OPEN_TASK = ("ready", "in_progress", "code_review", "ready_for_testing", "testing", "bug_reported", "blocked", "human_review")
# where each approval is decided in the UI
APPROVAL_PLACE = {"PROJECT_INCEPTION": "idea", "REQUIREMENT_ANALYSIS": "requirements", "SPRINT_PLAN": "sprints",
                  "RELEASE": "sprints", "MERGE": "sprints", "UX_UPDATE": "requirements"}


# --- overview ----------------------------------------------------------------------------------------

@router.get("/dashboard")
def dashboard(db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Every active project you can see at a glance, plus what waits for you and what the agents are doing."""
    visible = accessible_project_ids(db, user)
    statement = select(Project).where(Project.status != "archived")
    if visible is not None:
        statement = statement.where(Project.id.in_(visible))
    projects = db.scalars(statement.order_by(Project.updated_at.desc())).all()
    ids = [p.id for p in projects]
    items = []
    for project in projects:
        pid = project.id
        reqs = dict(db.execute(select(Requirement.analysis_status, func.count()).where(Requirement.project_id == pid)
                               .group_by(Requirement.analysis_status)).all())
        tasks = dict(db.execute(select(Task.status, func.count()).where(Task.project_id == pid).group_by(Task.status)).all())
        sprint = db.scalar(select(Sprint).where(Sprint.project_id == pid, Sprint.status == "active"))
        sprint_view = None
        if sprint:
            rows = db.execute(select(Task.status, Task.estimate_points).where(Task.sprint_id == sprint.id)).all()
            sprint_view = {"id": sprint.id, "key": sprint.key, "goal": sprint.goal, "end_date": sprint.end_date,
                           "planned_points": sum(p for _, p in rows), "done_points": sum(p for s, p in rows if s == "done")}
        last = db.scalar(select(func.max(AuditLog.created_at)).where(AuditLog.project_id == pid))
        items.append({
            "id": pid, "name": project.name, "language": project.language, "inception_status": project.inception_status,
            "requirements": reqs, "tasks": tasks, "open_tasks": sum(tasks.get(s, 0) for s in OPEN_TASK),
            "done_tasks": tasks.get("done", 0), "needs_human": tasks.get("human_review", 0) + tasks.get("blocked", 0),
            "active_sprint": sprint_view,
            "open_bugs": db.scalar(select(func.count(Bug.id)).where(Bug.project_id == pid, Bug.status == "open")) or 0,
            "pending_approvals": db.scalar(select(func.count(Approval.id)).where(Approval.project_id == pid,
                                                                               Approval.status == "pending")) or 0,
            "last_activity": last})
    since = datetime.now(timezone.utc) - timedelta(days=7)
    tokens = db.execute(select(func.coalesce(func.sum(AgentRun.input_tokens), 0), func.coalesce(func.sum(AgentRun.output_tokens), 0),
                               func.count(AgentRun.id)).where(AgentRun.started_at >= since, AgentRun.project_id.in_(ids))).one()
    return {"projects": items,
            "pending_approvals": sum(p["pending_approvals"] for p in items),
            "agents_running": db.scalar(select(func.count(AgentRun.id)).where(AgentRun.status == "running",
                                                                               AgentRun.project_id.in_(ids))) or 0,
            "needs_human": sum(p["needs_human"] for p in items),
            "last_7_days": {"agent_runs": tokens[2], "input_tokens": tokens[0], "output_tokens": tokens[1]},
            "simulation": settings.llm_default_mode == "simulation"}


# --- approvals inbox ----------------------------------------------------------------------------------------

def _approval_summary(db: Session, approval: Approval) -> str:
    data = approval.requested_data or {}
    if approval.approval_type == "REQUIREMENT_ANALYSIS":
        requirement = db.scalar(select(Requirement).where(Requirement.project_id == approval.project_id,
                                                          Requirement.key == data.get("requirement_key", "")))
        return f"{requirement.key} · {requirement.title}" if requirement else "Requirement analysis"
    if approval.approval_type == "SPRINT_PLAN":
        return f"{data.get('sprint', '')} · {data.get('points', '')}/{data.get('capacity', '')} points"
    if approval.approval_type in ("RELEASE", "MERGE"):
        return f"{data.get('sprint', '')} {data.get('repository') or data.get('pr') or ''}".strip()
    if approval.approval_type == "UX_UPDATE":
        return "UX revision of " + ", ".join(data.get("stories", []))
    return ", ".join(f"{k}: {v}" for k, v in list(data.items())[:3] if isinstance(v, (str, int)))


@router.get("/approvals")
def approvals_inbox(status: str = "pending", db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Approvals across your projects, newest first, with where to decide them."""
    statement = select(Approval, Project.name).join(Project, Project.id == Approval.project_id).where(Approval.status == status)
    visible = accessible_project_ids(db, user)
    if visible is not None:
        statement = statement.where(Approval.project_id.in_(visible))
    rows = db.execute(statement.order_by(Approval.created_at.desc()).limit(200)).all()
    granted: dict = {}

    def can_decide(a: Approval) -> bool:
        if a.project_id not in granted:
            granted[a.project_id] = permissions_for(db, user, a.project_id)[1]
        return ("releases.approve" if a.approval_type in ("RELEASE", "MERGE") else "approvals.decide") in granted[a.project_id]
    return [{"id": a.id, "can_decide": can_decide(a), "project_id": a.project_id, "project": name, "type": a.approval_type, "status": a.status,
             "requested_by": a.requested_by, "created_at": a.created_at, "summary": _approval_summary(db, a),
             "place": APPROVAL_PLACE.get(a.approval_type, "requirements"), "data": a.requested_data,
             "decided_by": a.decided_by, "decided_at": a.decided_at, "decision": a.decision} for a, name in rows]


# --- activity: recent events and the live stream ----------------------------------------------------------------

def _events_since(project_id: uuid.UUID | None, since: datetime, limit: int = 200,
                  visible: set[uuid.UUID] | None = None) -> list[dict]:
    with SessionLocal() as db:
        names = dict(db.execute(select(Project.id, Project.name)).all())
        audit = select(AuditLog).where(AuditLog.created_at > since)
        runs = select(AgentRun).where(or_(AgentRun.started_at > since, AgentRun.finished_at > since))
        if project_id:
            audit, runs = audit.where(AuditLog.project_id == project_id), runs.where(AgentRun.project_id == project_id)
        if visible is not None:  # members see their projects' events only, never platform-wide ones
            audit, runs = audit.where(AuditLog.project_id.in_(visible)), runs.where(AgentRun.project_id.in_(visible))
        events = []
        for log in db.scalars(audit.order_by(AuditLog.created_at.desc()).limit(limit)):
            events.append({"id": f"a-{log.id}", "at": log.created_at.isoformat(), "kind": "action",
                           "project_id": str(log.project_id) if log.project_id else None,
                           "project": names.get(log.project_id), "actor": log.actor, "action": log.action,
                           "entity": log.entity_type, "detail": _detail(log)})
        for run in db.scalars(runs.order_by(AgentRun.started_at.desc()).limit(limit)):
            finished = run.finished_at and run.finished_at > since
            at = run.finished_at if finished else run.started_at
            events.append({"id": f"r-{run.id}-{'end' if finished else 'start'}", "at": at.isoformat(), "kind": "agent",
                           "project_id": str(run.project_id) if run.project_id else None,
                           "project": names.get(run.project_id), "actor": provenance.AGENT_NAMES.get(run.agent_key, run.agent_key),
                           "action": f"agent.{run.status}" if finished else "agent.started", "entity": run.agent_key,
                           "detail": {"model": run.model_name, "provider": run.model_provider, "attempts": run.attempts,
                                      "tokens": (run.input_tokens or 0) + (run.output_tokens or 0) if finished else None,
                                      "agent_run_id": str(run.id)}})
        events.sort(key=lambda e: e["at"])
        return events[-limit:]


def _detail(log: AuditLog) -> dict:
    after = log.after or {}
    keep = ("key", "status", "note", "sprint", "pr", "agent", "decision", "comment", "task", "severity", "mode")
    return {k: (str(v)[:200] if not isinstance(v, (int, float, bool)) else v) for k, v in after.items() if k in keep and v}


@router.get("/activity")
def activity(project_id: uuid.UUID | None = None, hours: int = Query(default=24, ge=1, le=24 * 30),
             limit: int = Query(default=100, ge=1, le=500), db: Session = Depends(get_db),
             user: CurrentUser = Depends(get_current_user)):
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    return list(reversed(_events_since(project_id, since, limit, accessible_project_ids(db, user))))


@router.get("/events/stream")
async def event_stream(request: Request, project_id: uuid.UUID | None = None,
                       timeout: int = Query(default=300, ge=1, le=3600), user: CurrentUser = Depends(get_current_user)):
    """Server-sent events: every action and agent start/finish as it happens. Read it with fetch() (the token goes
    in the Authorization header, never in the URL); the stream ends after `timeout` seconds and the client reconnects."""
    def visible() -> set[uuid.UUID] | None:
        with SessionLocal() as db:  # re-read: a member removed from a project stops seeing it
            return accessible_project_ids(db, user)

    async def generate():
        cursor = datetime.now(timezone.utc) - timedelta(seconds=2)
        seen: set[str] = set()
        started = last_ping = time.monotonic()
        yield "retry: 3000\n\n"
        while time.monotonic() - started < timeout:
            if await request.is_disconnected():
                return
            events = await run_in_threadpool(lambda: _events_since(project_id, cursor, 200, visible()))
            fresh = [e for e in events if e["id"] not in seen]
            for event in fresh:
                yield f"id: {event['id']}\nevent: activity\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
            if fresh:
                seen = {e["id"] for e in fresh} | {e["id"] for e in events if e["at"] >= fresh[-1]["at"]}
                cursor = datetime.fromisoformat(fresh[-1]["at"]) - timedelta(seconds=1)  # re-read the last second
            if time.monotonic() - last_ping > 15:
                last_ping = time.monotonic()
                yield ": keep-alive\n\n"
            await asyncio.sleep(1)
        yield "event: end\ndata: {}\n\n"
    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# --- usage and cost --------------------------------------------------------------------------------------------

def _prices() -> dict:
    try:
        return {k: tuple(v) for k, v in json.loads(settings.model_prices).items()} if settings.model_prices else {}
    except (ValueError, TypeError):
        return {}


@router.get("/usage")
def usage_report(project_id: uuid.UUID | None = None, days: int = Query(default=30, ge=1, le=365),
                 db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Agent runs, tokens, failures and duration by agent, model, project, kind of work and day; cost when model
    prices are configured (MODEL_PRICES). Simulated runs show estimated tokens and no cost."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    statement = (select(AgentRun, WorkflowRun.workflow_type, Project.name)
                 .join(WorkflowRun, WorkflowRun.id == AgentRun.workflow_run_id, isouter=True)
                 .join(Project, Project.id == AgentRun.project_id, isouter=True)
                 .where(AgentRun.started_at >= since))
    if project_id:
        statement = statement.where(AgentRun.project_id == project_id)
    visible = accessible_project_ids(db, user)
    if visible is not None:
        statement = statement.where(AgentRun.project_id.in_(visible))
    prices = _prices()
    groups = {k: defaultdict(lambda: {"runs": 0, "failed": 0, "input_tokens": 0, "output_tokens": 0, "cost": 0.0,
                                      "duration_ms": 0, "simulated": 0})
              for k in ("agent", "model", "project", "work", "day")}
    total = {"runs": 0, "failed": 0, "input_tokens": 0, "output_tokens": 0, "cost": 0.0, "simulated": 0, "priced": 0}
    for run, work, project in db.execute(statement).all():
        simulated = run.model_provider in ("simulation", "fake")
        price = None if simulated else prices.get(run.model_name or "")
        cost = (price[0] * (run.input_tokens or 0) + price[1] * (run.output_tokens or 0)) / 1e6 if price else 0.0
        duration = int((run.finished_at - run.started_at).total_seconds() * 1000) if run.finished_at and run.started_at else 0
        keys = {"agent": provenance.AGENT_NAMES.get(run.agent_key, run.agent_key),
                "model": f"{'Simulated ' if simulated else ''}{run.model_name or '?'}", "project": project or "–",
                "work": work or "–", "day": run.started_at.date().isoformat()}
        for group, key in keys.items():
            row = groups[group][key]
            row["runs"] += 1
            row["failed"] += run.status == "failed"
            row["input_tokens"] += run.input_tokens or 0
            row["output_tokens"] += run.output_tokens or 0
            row["cost"] += cost
            row["duration_ms"] += duration
            row["simulated"] += simulated
        total["runs"] += 1
        total["failed"] += run.status == "failed"
        total["input_tokens"] += run.input_tokens or 0
        total["output_tokens"] += run.output_tokens or 0
        total["cost"] += cost
        total["simulated"] += simulated
        total["priced"] += bool(price)

    def rows(group):
        out = [{"name": k, **v, "cost": round(v["cost"], 4), "avg_duration_ms": v["duration_ms"] // max(v["runs"], 1)}
               for k, v in groups[group].items()]
        return sorted(out, key=(lambda r: r["name"]) if group == "day" else (lambda r: -(r["input_tokens"] + r["output_tokens"])))
    total["cost"] = round(total["cost"], 4)
    return {"days": days, "project_id": project_id, "total": total, "prices_configured": bool(prices),
            **{f"by_{g}": rows(g) for g in groups}}


# --- task details ------------------------------------------------------------------------------------------------

@router.get("/projects/{project_id}/tasks/{task_key}/details")
def task_details(project_id: uuid.UUID, task_key: str, db: Session = Depends(get_db)):
    """Everything about one task: card, story, dependencies, history, agent runs, reviews, tests, bugs."""
    get_project_or_404(project_id, db)
    task = _task(db, project_id, task_key)
    deps = db.scalars(select(Task).join(TaskDependency, TaskDependency.depends_on_id == Task.id)
                      .where(TaskDependency.task_id == task.id)).all()
    dependents = db.scalars(select(Task).join(TaskDependency, TaskDependency.task_id == Task.id)
                            .where(TaskDependency.depends_on_id == task.id)).all()
    events = db.scalars(select(TaskEvent).where(TaskEvent.task_id == task.id).order_by(TaskEvent.created_at)).all()
    executions = db.scalars(select(TaskExecution).where(TaskExecution.task_id == task.id)
                            .order_by(TaskExecution.created_at.desc())).all()
    story = task.story
    sprint = db.get(Sprint, task.sprint_id) if task.sprint_id else None
    return {"card": task_card(db, task), "description": task.description, "acceptance_criteria": task.acceptance_criteria,
            "story": {"key": story.key, "title": story.title, "as_a": story.as_a, "i_want": story.i_want,
                      "so_that": story.so_that, "status": story.status},
            "requirement": db.get(Requirement, story.feature.requirement_id).key, "sprint": sprint.key if sprint else None,
            "depends_on": [{"key": t.key, "title": t.title, "status": t.status} for t in deps],
            "dependents": [{"key": t.key, "title": t.title, "status": t.status} for t in dependents],
            "events": [{"from": e.from_status, "to": e.to_status, "actor": e.actor, "note": e.note, "evidence": e.evidence,
                        "at": e.created_at} for e in events],
            "executions": [execution.summary(db, e) for e in executions],
            "quality": quality.task_quality(db, task)}


# --- settings --------------------------------------------------------------------------------------------------

@router.get("/settings/effective")
def effective_settings(db: Session = Depends(get_db)):
    """How this installation runs (no secrets: only whether they are set)."""
    return {
        "agents": {"default_mode": settings.llm_default_mode, "cloud_provider": settings.llm_cloud_provider,
                   "cloud_model": settings.llm_cloud_model or "claude-opus-5-5", "cloud_effort": settings.llm_cloud_effort,
                   "cloud_key_set": bool(settings.llm_cloud_api_key), "local_model": settings.llm_local_model,
                   "local_agents": settings.llm_local_agents, "web_research": settings.llm_web_research,
                   "simulation_delay_seconds": settings.simulation_delay_seconds},
        "development": {"execution_backend": settings.execution_backend, "executor_token_set": bool(settings.executor_token),
                        "sandbox_timeout_seconds": settings.sandbox_timeout_seconds,
                        "dev_max_attempts": settings.dev_max_attempts, "execution_max_concurrent": settings.execution_max_concurrent},
        "quality": {"auto_quality": settings.auto_quality, "qa_max_failed_rounds": settings.qa_max_failed_rounds,
                    "ux_screenshot_image": settings.ux_screenshot_image or None},
        "releases": {"release_poll_seconds": settings.release_poll_seconds,
                     "release_poll_minutes": settings.release_poll_minutes},
        "projects": {"inception_gate": settings.inception_gate, "import_max_archive_mb": settings.import_max_archive_mb,
                     "credentials_encryption_key_set": bool(settings.credentials_encryption_key)},
        "costs": {"model_prices": _prices()},
        "credentials": [{"id": c.id, "name": c.name, "host": c.host, "token_hint": c.token_hint, "last_used_at": c.last_used_at}
                        for c in db.scalars(select(RepositoryCredential).order_by(RepositoryCredential.name))],
    }
