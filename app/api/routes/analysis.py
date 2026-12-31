"""Requirement analysis, approvals, backlog, knowledge graph, traceability and reports."""
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.specs import PIPELINE
from app.llm.catalog import CLOUD_MODELS, EFFORTS, ModelChoice, ModelSelection, default_choice, ollama_models, validate_choice
from app.api.routes.projects import ensure_writable, get_project_or_404
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.models.agent import AgentRun, AgentRunAttempt
from app.models.backlog import Concept, Feature, Report, Task, TaskDependency, TraceLink, UserStory
from app.models.project import Requirement
from app.models.workflow import Approval, WorkflowRun
from app.services import analysis, provenance, questions, reports, stopping
from app.services.audit import record_audit

router = APIRouter()


# --- schemas -------------------------------------------------------------------

class AgentStep(BaseModel):
    agent_key: str
    display_name: str
    status: Literal["pending", "running", "succeeded", "failed", "reused", "stopped", "skipped"]
    agent_run_id: uuid.UUID | None = None
    provider: str | None = None
    simulated: bool = False
    effort: str | None = None
    skills: list[str] = Field(default_factory=list)
    model: str | None = None
    attempts: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    duration_seconds: float | None = Field(default=None, description="How long the agent took (all attempts)")
    started_at: datetime | None = None
    finished_at: datetime | None = None
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    earlier_output_from: datetime | None = Field(
        default=None, description="Skipped: when the earlier analysis whose output was used for it ran")


class WorkflowRunRead(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    requirement_id: uuid.UUID | None
    status: str
    current_step: str | None
    error: str | None
    feedback: str | None
    models: dict
    steps: list[AgentStep]
    approval_id: uuid.UUID | None
    report_id: uuid.UUID | None
    created_at: datetime
    questions: list[dict] = Field(default_factory=list, description="The agents' questions, with any saved answer")
    answers: list[dict] = Field(default_factory=list, description="Answers given in this and earlier rounds")
    reused: dict = Field(default_factory=dict, description="Steps whose output was reused: agent -> run id")
    rerun_agent: str | None = Field(default=None, description="The one agent run again on its own in this run")
    revises_run_id: str | None = Field(default=None, description="The approved analysis this one revises")
    replaced: dict | None = Field(default=None, description="When an approved revision replaced the earlier analysis")
    from_step: str | None = None
    improvement: bool = False
    stop_requested: bool = False


class AnalyzeRequest(BaseModel):
    models: ModelSelection | None = Field(
        default=None, description="Model for all agents (`default`) and/or per agent (`agents`). Omit to use the defaults.")
    feedback: str | None = Field(default=None, max_length=8000,
                                 description="Re-analysis: what should change (given to every agent)")


class DecisionRequest(BaseModel):
    decision: Literal["approve", "reject", "request_changes"]
    comment: str | None = Field(default=None, max_length=10000)
    create_requirements: bool = Field(default=True, description="Idea analysis only: create the proposed requirements")
    apply_brief: bool = Field(default=True, description="Idea analysis only: update the brief with the proposed one")
    override_choices: dict[str, str] | None = Field(
        default=None, description="Revision of an approved analysis: per item of GET /workflow-runs/{id}/override-plan "
                                  "(its id), update|keep, retire|keep or add|skip; items not given use their default")


class AnswerItem(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(default="", max_length=10000, description="The owner's own words (added after any choices)")
    selected: list[str] = Field(default_factory=list, max_length=10, description="Chosen suggested answers")
    added: bool = Field(default=False, description="A question the owner adds themselves")


class AnswersRequest(BaseModel):
    answers: list[AnswerItem] = Field(default_factory=list, max_length=100)
    comment: str | None = Field(default=None, max_length=10000)
    save_only: bool = Field(default=False, description="Save the answers without continuing the analysis")


class AnswersResult(BaseModel):
    approval_id: uuid.UUID
    status: str
    saved: int
    new_workflow_run_id: uuid.UUID | None = None


class DecisionResult(BaseModel):
    approval_id: uuid.UUID
    status: str
    new_workflow_run_id: uuid.UUID | None = None
    created_requirements: list[str] = Field(default_factory=list)
    not_ready: list[dict] = Field(default_factory=list)


class ApprovalRead(BaseModel):
    id: uuid.UUID
    approval_type: str
    status: str
    workflow_run_id: uuid.UUID | None
    requested_data: dict
    decision: str | None
    decided_by: str | None
    decided_at: datetime | None
    created_at: datetime


class ReportSummary(BaseModel):
    id: uuid.UUID
    kind: str
    subject_type: str
    subject_id: uuid.UUID
    title: str
    workflow_run_id: uuid.UUID | None
    created_at: datetime


# --- helpers -------------------------------------------------------------------

def _duration(agent_run) -> float | None:
    if agent_run is None or agent_run.started_at is None:
        return None
    end = agent_run.finished_at or datetime.now(timezone.utc)  # still running: the time so far
    return round((end - agent_run.started_at).total_seconds(), 1)


def _run_read(db: Session, run: WorkflowRun, pipeline=PIPELINE) -> WorkflowRunRead:
    agent_runs = db.scalars(select(AgentRun).where(AgentRun.workflow_run_id == run.id)
                            .order_by(AgentRun.created_at)).all()
    latest = {r.agent_key: r for r in agent_runs}  # last attempt per agent wins
    warnings = run.state_snapshot.get("warnings", {})
    steps = []
    reused = run.state_snapshot.get("reused") or {}
    for spec in pipeline:
        r = latest.get(spec.key)
        if r is None and spec.key in reused:  # show the agent run whose output was reused
            r = db.scalar(select(AgentRun).where(AgentRun.workflow_run_id == uuid.UUID(reused[spec.key]),
                                                 AgentRun.agent_key == spec.key).order_by(AgentRun.created_at.desc()))
        carried = (run.state_snapshot.get("skipped_reused") or {}).get(spec.key)
        if carried:  # skipped, and its earlier output was used: show the agent run that produced it
            state = "skipped"
            r = db.scalar(select(AgentRun).where(AgentRun.workflow_run_id == uuid.UUID(carried),
                                                 AgentRun.agent_key == spec.key, AgentRun.status == "succeeded")
                          .order_by(AgentRun.created_at.desc()))
        elif spec.key in (run.state_snapshot.get("skipped") or []):
            state, r = "skipped", None
        elif spec.key in reused:
            state = "reused"
        elif spec.key in run.state_snapshot["outputs"]:
            state = "succeeded"
        elif r is not None and r.status in ("running", "failed", "stopped"):
            state = r.status
        else:
            state = "pending"
        info = provenance.describe(r) if r else {}
        steps.append(AgentStep(agent_key=spec.key, display_name=spec.display_name, status=state,
                               agent_run_id=r.id if r else None, provider=info.get("provider"),
                               simulated=info.get("simulated", False), effort=info.get("effort"),
                               skills=info.get("skills", []), model=r.model_name if r else None, attempts=r.attempts if r else None,
                               input_tokens=r.input_tokens if r else None, output_tokens=r.output_tokens if r else None,
                               duration_seconds=_duration(r), started_at=r.started_at if r else None,
                               finished_at=r.finished_at if r else None,
                               warnings=warnings.get(spec.key, []), error=r.error_message if r and state == "failed" else None,
                               earlier_output_from=(db.get(WorkflowRun, uuid.UUID(carried)).created_at
                                                    if carried and db.get(WorkflowRun, uuid.UUID(carried)) else None)))
    approval = db.scalar(select(Approval).where(Approval.workflow_run_id == run.id))
    report_id = db.scalar(select(Report.id).where(Report.workflow_run_id == run.id,
                                                  Report.kind.in_(("requirement_analysis", "project_inception"))))
    requirement_id = run.state_snapshot.get("requirement_id")
    return WorkflowRunRead(id=run.id, project_id=run.project_id,
                           requirement_id=uuid.UUID(requirement_id) if requirement_id else None, status=run.status,
                           current_step=run.current_step, error=run.state_snapshot.get("error"),
                           feedback=run.state_snapshot.get("feedback"),
                           models=run.state_snapshot.get("models") or {}, steps=steps,
                           approval_id=approval.id if approval else None, report_id=report_id, created_at=run.created_at,
                           questions=questions.questions_for(run), answers=questions.history(run),
                           reused=run.state_snapshot.get("reused") or {}, from_step=run.state_snapshot.get("from_step"),
                           improvement=bool(run.state_snapshot.get("improvement")),
                           rerun_agent=run.state_snapshot.get("rerun_agent"),
                           revises_run_id=run.state_snapshot.get("revises_run_id"), replaced=run.state_snapshot.get("replaced"),
                           stop_requested=stopping.requested_by(run.id) is not None)


def _requirement(db: Session, project_id: uuid.UUID, requirement_ref: str) -> Requirement:
    """Accept either the requirement UUID or its key (R-3)."""
    statement = select(Requirement).where(Requirement.project_id == project_id)
    try:
        statement = statement.where(Requirement.id == uuid.UUID(requirement_ref))
    except ValueError:
        statement = statement.where(Requirement.key == requirement_ref.upper())
    requirement = db.scalar(statement)
    if requirement is None:
        raise HTTPException(status_code=404, detail="Requirement not found")
    return requirement


def design_roles(task: Task) -> list[str]:
    from app.services.graphics import suggestions
    return [role for role, s in suggestions(task).items() if s["suggested"]]


def graphics_suggestion(task: Task) -> dict:
    from app.services.graphics import suggestion
    return suggestion(task)


def _story_dict(story: UserStory, deps: dict[uuid.UUID, list[str]], prov: dict[uuid.UUID, dict],
                sprints: dict | None = None, extras: dict | None = None) -> dict:
    """Every item carries `produced_by`: the agent, model, effort and skills that produced it."""
    by = lambda item: prov.get(item.source_agent_run_id)  # noqa: E731
    return {
        "id": story.id, "key": story.key, "title": story.title, "as_a": story.as_a, "i_want": story.i_want,
        "so_that": story.so_that, "priority": story.priority, "status": story.status, "produced_by": by(story),
        "created_at": story.created_at, "updated_at": story.updated_at,
        "acceptance_criteria": [{"kind": c.kind, "text": c.text, "source_agent": c.source_agent, "produced_by": by(c)}
                                for c in story.criteria],
        "ux_spec": None if story.ux_spec is None else {
            "user_flow": story.ux_spec.user_flow, "screens": story.ux_spec.screens, "states": story.ux_spec.states,
            "accessibility": story.ux_spec.accessibility, "microcopy": story.ux_spec.microcopy,
            "usability_risks": story.ux_spec.usability_risks, "produced_by": by(story.ux_spec)},
        "test_scenarios": [{"title": t.title, "type": t.type, "steps": t.steps, "expected_result": t.expected_result,
                            "produced_by": by(t)} for t in story.test_scenarios],
        "tasks": [{"id": t.id, "key": t.key, "title": t.title, "type": t.type, "status": t.status,
                   "estimate_points": t.estimate_points, "acceptance_criteria": t.acceptance_criteria,
                   "created_at": t.created_at, "updated_at": t.updated_at,
                   "depends_on": deps.get(t.id, []), "sprint": (sprints or {}).get(t.sprint_id), "produced_by": by(t),
                   "needs_graphics": t.needs_graphics,
                   "graphics_suggested": graphics_suggestion(t)["suggested"],
                   "design_roles": design_roles(t),
                   **((extras or {}).get(t.id) or {"attachments": [], "design_variants": 0, "execution": None})}
                  for t in story.tasks],
    }


def _task_extras(db: Session, task_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict]:
    """What is attached to each task: the chosen graphics, how many design variants wait for a choice, and the latest
    development run (agent work: commit, tests)."""
    from app.models.backlog import TaskExecution
    from app.models.design import DesignAsset
    extras: dict[uuid.UUID, dict] = {}
    if not task_ids:
        return extras
    blank = lambda: {"attachments": [], "design_variants": 0, "execution": None}  # noqa: E731
    for a in db.scalars(select(DesignAsset).where(DesignAsset.task_id.in_(task_ids)).order_by(DesignAsset.created_at)):
        item = extras.setdefault(a.task_id, blank())
        if a.status == "selected":
            preview = next((f for f in ("desktop.png", "png", "svg") if f in a.files), None)  # UI: its screenshot
            item["attachments"].append({"kind": "design", "role": a.role, "id": a.id, "name": a.name, "design_kind": a.kind,
                                        "formats": sorted(a.files), "preview": preview})
        elif a.status == "proposed":
            item["design_variants"] += 1
    for ex in db.scalars(select(TaskExecution).where(TaskExecution.task_id.in_(task_ids)).order_by(TaskExecution.created_at)):
        extras.setdefault(ex.task_id, blank())["execution"] = {
            "id": ex.id, "status": ex.status, "agent_key": ex.agent_key, "commit": ex.commit_sha,
            "tests_passed": ex.tests_passed, "changed_files": len(ex.changed_files or [])}
    return extras


def _backlog(db: Session, features: list[Feature]) -> list[dict]:
    task_ids = [t.id for f in features for s in f.stories for t in s.tasks]
    deps: dict[uuid.UUID, list[str]] = defaultdict(list)
    if task_ids:
        keys = dict(db.execute(select(Task.id, Task.key).where(Task.project_id == features[0].project_id)).all())
        for dep in db.scalars(select(TaskDependency).where(TaskDependency.task_id.in_(task_ids))).all():
            deps[dep.task_id].append(keys[dep.depends_on_id])
    stories = [s for f in features for s in f.stories]
    prov = provenance.lookup(db, [f.source_agent_run_id for f in features]
                             + [i.source_agent_run_id for s in stories
                                for i in [s, *s.criteria, *s.test_scenarios, *s.tasks, *([s.ux_spec] if s.ux_spec else [])]])
    if not features:
        return []
    from app.models.backlog import Sprint
    from app.services import delivery
    sprints = dict(db.execute(select(Sprint.id, Sprint.key).where(Sprint.project_id == features[0].project_id)).all())
    requirements = {r.id: r for r in db.scalars(select(Requirement).where(Requirement.project_id == features[0].project_id))}
    extras = _task_extras(db, task_ids)
    phase_of = {}
    for phase in delivery.phases_of(db, delivery.current_plan(db, features[0].project_id)):
        for fid in delivery.phase_feature_ids(db, phase):
            phase_of[fid] = {"key": phase.key, "name": phase.name, "status": phase.status}
    result = []
    for f in features:
        req = requirements.get(f.requirement_id)
        live = [t for s in f.stories for t in s.tasks if t.status != "cancelled"]
        result.append({"id": f.id, "key": f.key, "title": f.title, "description": f.description,
                       "business_value": f.business_value, "priority": f.priority, "status": f.status,
                       "created_at": f.created_at, "updated_at": f.updated_at,
                       "requirement_id": f.requirement_id, "requirement_key": req.key if req else None,
                       "requirement_title": req.title if req else None,
                       "requirement_priority": req.priority if req else None, "phase": phase_of.get(f.id),
                       "points": sum(t.estimate_points for t in live), "tasks_total": len(live),
                       "tasks_done": sum(t.status == "done" for t in live),
                       "produced_by": prov.get(f.source_agent_run_id),
                       "stories": [_story_dict(s, deps, prov, sprints, extras) for s in f.stories]})
    return result


# --- analysis workflow -----------------------------------------------------------

@router.post("/projects/{project_id}/requirements/{requirement_ref}/analyze", response_model=WorkflowRunRead,
             status_code=status.HTTP_202_ACCEPTED)
def analyze_requirement(project_id: uuid.UUID, requirement_ref: str, payload: AnalyzeRequest | None = None,
                        db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Run the six analysis agents on a requirement. Poll the returned workflow run for progress.

    Choose models in the body, e.g. Sonnet for everyone but Opus for the architect:
    `{"models": {"default": {"provider": "anthropic", "model": "claude-sonnet-5-5"},
                 "agents": {"solution_architect": {"provider": "anthropic", "model": "claude-opus-5-5", "effort": "xhigh"}}}}`
    """
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    from app.services.inception import require_passed
    require_passed(project)  # the idea stage comes first
    requirement = _requirement(db, project_id, requirement_ref)
    models = payload.models if payload else None
    if models:
        models.validate_for([spec.key for spec in PIPELINE])
    feedback = ((payload.feedback if payload else None) or "").strip() or None
    previous = None
    if requirement.analysis_status == "approved":
        # a re-analysis of an approved requirement (every agent again): a revision; the approved backlog stays in force
        # until the revision is approved, which then updates its epics, stories and tasks in place
        previous = db.scalar(select(WorkflowRun).where(
            WorkflowRun.workflow_type == analysis.WORKFLOW_TYPE, WorkflowRun.status == "approved",
            WorkflowRun.state_snapshot["requirement_id"].as_string() == str(requirement.id))
            .order_by(WorkflowRun.created_at.desc()))
    run = analysis.start_analysis(db, requirement, user.username, feedback=feedback, previous_run=previous, models=models)
    return _run_read(db, run)


class AnalyzeManyRequest(BaseModel):
    keys: list[str] | None = Field(default=None, max_length=100,
                                   description="Requirement keys (R-3, ...); omit to analyse every requirement not analysed yet")
    models: ModelSelection | None = None


class NewRequirement(BaseModel):
    title: str = Field(min_length=2, max_length=250)
    description: str = Field(min_length=5, max_length=50000)
    priority: Literal["low", "medium", "high", "critical"] = "medium"


class BulkRequirementsRequest(BaseModel):
    items: list[NewRequirement] = Field(min_length=1, max_length=50)
    analyse: bool = Field(default=False, description="Start the analysis of every new requirement right away")
    models: ModelSelection | None = None


@router.post("/projects/{project_id}/requirements/analyze", status_code=status.HTTP_202_ACCEPTED)
def analyze_requirements(project_id: uuid.UUID, payload: AnalyzeManyRequest, db: Session = Depends(get_db),
                         user: CurrentUser = Depends(get_current_user)):
    """Analyse several requirements in one go with the same models (each gets its own analysis run)."""
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    from app.services.inception import require_passed
    require_passed(project)
    if payload.models:
        payload.models.validate_for([spec.key for spec in PIPELINE])
    all_requirements = db.scalars(select(Requirement).where(Requirement.project_id == project_id)
                                  .order_by(Requirement.created_at)).all()
    if payload.keys is None:
        chosen = [r for r in all_requirements if r.analysis_status in ("not_analyzed", "failed", "rejected")]
    else:
        wanted = {k.upper() for k in payload.keys}
        chosen = [r for r in all_requirements if r.key in wanted]
        missing = wanted - {r.key for r in chosen}
        if missing:
            raise HTTPException(status_code=404, detail=f"Unknown requirements: {', '.join(sorted(missing))}")
    if not chosen:
        raise HTTPException(status_code=409, detail="No requirement to analyse")
    return analysis.start_many(db, chosen, user.username, payload.models)


@router.post("/projects/{project_id}/requirements/bulk", status_code=status.HTTP_201_CREATED)
def create_requirements(project_id: uuid.UUID, payload: BulkRequirementsRequest, db: Session = Depends(get_db),
                        user: CurrentUser = Depends(get_current_user)):
    """Add several requirements at once, and optionally analyse all of them right away."""
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    if payload.analyse:
        from app.core.access import require
        from app.services.inception import require_passed
        require(db, user, project_id, "agents.run")
        require_passed(project)
        if payload.models:
            payload.models.validate_for([spec.key for spec in PIPELINE])
    created = analysis.create_requirements(db, project, [i.model_dump() for i in payload.items], user.username)
    result = {"created": [r.key for r in created], "started": [], "skipped": []}
    if payload.analyse:
        result.update(analysis.start_many(db, created, user.username, payload.models))
    return result


@router.get("/projects/{project_id}/requirements/{requirement_ref}/analysis")
def requirement_analysis(project_id: uuid.UUID, requirement_ref: str, db: Session = Depends(get_db)):
    """Latest analysis run of a requirement and the backlog it produced."""
    requirement = _requirement(db, project_id, requirement_ref)
    runs = db.scalars(select(WorkflowRun).where(
        WorkflowRun.workflow_type == analysis.WORKFLOW_TYPE,
        WorkflowRun.state_snapshot["requirement_id"].as_string() == str(requirement.id))
        .order_by(WorkflowRun.created_at.desc())).all()
    features = db.scalars(select(Feature).where(Feature.requirement_id == requirement.id).order_by(Feature.key)).all()
    return {"requirement": {"id": requirement.id, "key": requirement.key, "title": requirement.title,
                            "analysis_status": requirement.analysis_status},
            "latest_run": _run_read(db, runs[0]) if runs else None,
            "previous_run_ids": [r.id for r in runs[1:]],
            "backlog": _backlog(db, features)}


@router.get("/workflow-runs/{run_id}", response_model=WorkflowRunRead)
def get_workflow_run(run_id: uuid.UUID, db: Session = Depends(get_db)):
    run = db.get(WorkflowRun, run_id)
    if run is None or run.workflow_type != analysis.WORKFLOW_TYPE:
        raise HTTPException(status_code=404, detail="Workflow run not found")
    return _run_read(db, run)


class RetryRequest(BaseModel):
    agent_key: str | None = Field(default=None, description="The agent to retry with `choice` (the stopped or failed one)")
    choice: ModelChoice | None = Field(default=None, description="The model (and effort) for that agent from now on")


def _retry_choice(payload: "RetryRequest | None", pipeline) -> tuple[str | None, ModelChoice | None]:
    if not payload or not payload.choice:
        return None, None
    keys = [s.key for s in pipeline]
    if payload.agent_key not in keys:
        raise HTTPException(status_code=422, detail=f"agent_key must be one of {', '.join(keys)}")
    validate_choice(payload.choice, payload.agent_key)
    return payload.agent_key, payload.choice


@router.get("/workflow-runs/{run_id}/console")
def run_console(run_id: uuid.UUID, after: int = 0, before: int = 0, db: Session = Depends(get_db)):
    """The run's console: what the platform did, the agent CLI's terminal output and sandbox commands, line by line.
    Poll with `after` = the last line id you have; `running` tells whether more lines may come."""
    from app.services import console
    run = db.get(WorkflowRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Workflow run not found")
    cards, current = {}, None
    if run.workflow_type == "sprint_run":  # with the agents' own output for each card (developer, reviewers, Tester)
        from app.services import sprint_run
        cards = sprint_run.child_runs(db, run)
        current = sprint_run.working_card(db, cards)
    if before:  # the full log: the 2000 lines before this one
        rows = console.lines(db, [run_id, *cards], 0, newest=True, before=before)
    else:
        rows = console.lines(db, [run_id, *cards], after, newest=after == 0)  # (opened: the newest lines first)
    return {"status": run.status, "running": run.status in ("queued", "running", "stopping") or current is not None,
            "current": current,
            "lines": [{"id": r.id, "at": r.created_at, "agent_key": r.agent_key, "stream": r.stream, "text": r.text,
                       "task": cards.get(r.workflow_run_id)} for r in rows]}


@router.post("/workflow-runs/{run_id}/resume", response_model=WorkflowRunRead, status_code=status.HTTP_202_ACCEPTED)
def resume_workflow_run(run_id: uuid.UUID, payload: RetryRequest | None = None, db: Session = Depends(get_db),
                        user: CurrentUser = Depends(get_current_user)):
    """Continue a failed or stopped analysis from the first agent that has not finished, optionally with another
    model for that agent. The finished agents' outputs and the inputs are kept."""
    run = db.get(WorkflowRun, run_id)
    if run is None or run.workflow_type != analysis.WORKFLOW_TYPE:
        raise HTTPException(status_code=404, detail="Workflow run not found")
    ensure_writable(get_project_or_404(run.project_id, db))
    agent_key, choice = _retry_choice(payload, PIPELINE)
    return _run_read(db, analysis.resume_analysis(db, run, user.username, agent_key, choice))


@router.post("/workflow-runs/{run_id}/stop", response_model=WorkflowRunRead, status_code=status.HTTP_202_ACCEPTED)
def stop_workflow_run(run_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Stop a running idea or requirement analysis, delivery planning or design run. The agent at work is stopped (a
    non-interactive agent's process is killed); the finished agents' outputs are kept, so you can retry it, with
    another model if you like."""
    from app.agents.inception_specs import INCEPTION_PIPELINE
    from app.services import inception, stopping
    run = db.get(WorkflowRun, run_id)
    if run is None or run.workflow_type not in (analysis.WORKFLOW_TYPE, inception.WORKFLOW_TYPE, "delivery_planning",
                                                "graphic_design"):
        raise HTTPException(status_code=404, detail="Workflow run not found")
    ensure_writable(get_project_or_404(run.project_id, db))
    from app.agents.plan_specs import PLAN_PIPELINE
    pipeline = {inception.WORKFLOW_TYPE: INCEPTION_PIPELINE, "delivery_planning": PLAN_PIPELINE}.get(run.workflow_type, PIPELINE)
    if run.workflow_type == "graphic_design":
        from app.services import graphics
        pipeline = [graphics.ROLES[run.state_snapshot.get("role", "graphic_designer")]["spec"]]
        if run.status == "queued" and run.state_snapshot.get("waiting_for"):  # not started: it ends at once
            run.status, run.current_step = "failed", "done"
            run.state_snapshot = {**run.state_snapshot, "waiting_for": None,
                                  "error": f"Stopped by {user.username} while waiting for the earlier role"}
            db.commit()
            return _run_read(db, run, pipeline)
    if run.workflow_type == analysis.WORKFLOW_TYPE:  # pending: cancelled at once; in progress: its agent is stopped
        analysis.stop_run(db, run, user.username)
        db.refresh(run)
        return _run_read(db, run, pipeline)
    if run.status not in ("queued", "running"):
        raise HTTPException(status_code=409, detail="Only a running analysis can be stopped")
    stopping.request(run.id, user.username)
    running = db.scalar(select(AgentRun).where(AgentRun.workflow_run_id == run.id, AgentRun.status == "running")
                        .order_by(AgentRun.created_at.desc()))
    if running is not None and running.model_provider == "agent_cli":
        stopping.cancel_bridge_call(str(running.id))
    record_audit(db, actor=user.username, action="analysis.stop_requested", entity_type="workflow_run", entity_id=run.id,
                 project_id=run.project_id, after={"agent": running.agent_key if running else None})
    db.commit()
    return _run_read(db, run, pipeline)


@router.post("/workflow-runs/{run_id}/rerun-agent", response_model=WorkflowRunRead, status_code=status.HTTP_202_ACCEPTED)
def rerun_single_agent(run_id: uuid.UUID, payload: RetryRequest, db: Session = Depends(get_db),
                       user: CurrentUser = Depends(get_current_user)):
    """Run one agent of a requirement analysis again on its own (optionally with another model). The other agents'
    outputs are kept as they are; the analysis it replaces is closed, and the new one waits in the queue."""
    run = db.get(WorkflowRun, run_id)
    if run is None or run.workflow_type != analysis.WORKFLOW_TYPE:
        raise HTTPException(status_code=404, detail="Requirement analysis not found")
    ensure_writable(get_project_or_404(run.project_id, db))
    if not payload.agent_key:
        raise HTTPException(status_code=422, detail="Choose the agent to rerun (agent_key)")
    choice = None
    if payload.choice:
        _, choice = _retry_choice(payload, PIPELINE)
    new = analysis.rerun_agent(db, run, payload.agent_key, user.username, choice)
    return _run_read(db, new)


@router.post("/projects/{project_id}/requirements/analysis/stop")
def stop_all_analyses(project_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Stop the whole analysis process: every pending requirement is cancelled, the one in progress is stopped."""
    ensure_writable(get_project_or_404(project_id, db))
    return analysis.stop_all(db, project_id, user.username)


# --- approvals -------------------------------------------------------------------

@router.get("/projects/{project_id}/approvals", response_model=list[ApprovalRead])
def list_approvals(project_id: uuid.UUID, status_filter: str | None = Query(default=None, alias="status"),
                   db: Session = Depends(get_db)):
    get_project_or_404(project_id, db)
    statement = select(Approval).where(Approval.project_id == project_id)
    if status_filter:
        statement = statement.where(Approval.status == status_filter)
    return db.scalars(statement.order_by(Approval.created_at.desc())).all()


@router.post("/approvals/{approval_id}/decision", response_model=DecisionResult)
def decide_approval(approval_id: uuid.UUID, payload: DecisionRequest, db: Session = Depends(get_db),
                    user: CurrentUser = Depends(get_current_user)):
    """approve: the draft backlog becomes the approved backlog.
    request_changes: drafts are discarded and the agents re-analyse with your comment.
    reject: drafts are discarded."""
    approval = db.get(Approval, approval_id)
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval not found")
    ensure_writable(get_project_or_404(approval.project_id, db))
    if approval.approval_type == "SPRINT_PLAN":
        from app.services import sprints as sprint_service

        sprint, not_ready = sprint_service.decide(db, approval, payload.decision, payload.comment, user.username)
        return DecisionResult(approval_id=approval.id, status=approval.status, not_ready=not_ready,
                              new_workflow_run_id=sprint.workflow_run_id if payload.decision == "request_changes" else None)
    if approval.approval_type == "UX_UPDATE":
        from app.services import ux_review

        change = ux_review.decide(db, approval, payload.decision, payload.comment, user.username)
        return DecisionResult(approval_id=approval.id, status=approval.status,
                              new_workflow_run_id=change.workflow_run_id if payload.decision == "request_changes" else None)
    if approval.approval_type in ("RELEASE", "MERGE"):
        from app.services import releases

        releases.decide(db, approval, payload.decision, payload.comment, user.username)
        return DecisionResult(approval_id=approval.id, status=approval.status)
    if approval.approval_type == "DELIVERY_PLAN":
        from app.services import delivery

        new_run = delivery.decide(db, approval, payload.decision, payload.comment, user.username)
        return DecisionResult(approval_id=approval.id, status=approval.status,
                              new_workflow_run_id=new_run.id if new_run else None)
    if approval.approval_type == "PROJECT_INCEPTION":
        from app.services import inception

        new_run, created = inception.decide(db, approval, payload.decision, payload.comment, user.username,
                                            payload.create_requirements, payload.apply_brief)
        return DecisionResult(approval_id=approval.id, status=approval.status,
                              new_workflow_run_id=new_run.id if new_run else None, created_requirements=created)
    new_run = analysis.decide(db, approval, payload.decision, payload.comment, user.username, payload.override_choices)
    return DecisionResult(approval_id=approval.id, status=approval.status,
                          new_workflow_run_id=new_run.id if new_run else None)


@router.get("/workflow-runs/{run_id}/override-plan")
def override_plan(run_id: uuid.UUID, db: Session = Depends(get_db)):
    """A revision of an approved analysis waiting for approval: what approving does to each approved epic, story and
    task (update, keep, retire, add), with their progress, so the owner can choose before approving."""
    run = db.get(WorkflowRun, run_id)
    if run is None or run.workflow_type != analysis.WORKFLOW_TYPE:
        raise HTTPException(status_code=404, detail="Analysis not found")
    return {"items": analysis.override_plan(db, run)}


@router.post("/approvals/{approval_id}/answers", response_model=AnswersResult)
def answer_questions(approval_id: uuid.UUID, payload: AnswersRequest, db: Session = Depends(get_db),
                     user: CurrentUser = Depends(get_current_user)):
    """Answer the agents' questions on an idea or requirement analysis that waits for your decision.
    save_only: keep the answers as a draft. Otherwise the answers (and comment) go back to the agents, which analyse
    again; every answer is kept for later rounds so the agents do not ask it again."""
    approval = db.get(Approval, approval_id)
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval not found")
    ensure_writable(get_project_or_404(approval.project_id, db))
    items = [a.model_dump() for a in payload.answers]
    run, new_run = questions.answer_and_continue(db, approval, items, payload.comment, user.username, payload.save_only)
    saved = len(run.state_snapshot.get("draft_answers") or {})
    return AnswersResult(approval_id=approval.id, status=approval.status, saved=saved,
                         new_workflow_run_id=new_run.id if new_run else None)


# --- backlog, tasks ---------------------------------------------------------------

@router.get("/projects/{project_id}/backlog-items/{item_key}")
def backlog_item(project_id: uuid.UUID, item_key: str, db: Session = Depends(get_db)):
    """One epic (F-n), story (S-n) or task (T-n): full description, requirement, parent and children, attachments,
    history of changes, the agent outputs that produced it, and the runs that worked on it (for their consoles)."""
    from app.services.item_details import details
    return details(db, get_project_or_404(project_id, db), item_key)


@router.get("/projects/{project_id}/backlog")
def project_backlog(project_id: uuid.UUID, include_drafts: bool = False, db: Session = Depends(get_db)):
    """Features -> stories (criteria, UX spec, tests) -> tasks. Approved items only unless include_drafts."""
    get_project_or_404(project_id, db)
    statement = select(Feature).where(Feature.project_id == project_id)
    if not include_drafts:
        statement = statement.where(Feature.status == "approved")
    return _backlog(db, db.scalars(statement.order_by(Feature.key)).all())


def _task(db: Session, project_id: uuid.UUID, task_key: str) -> Task:
    task = db.scalar(select(Task).where(Task.project_id == project_id, Task.key == task_key.upper()))
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@router.get("/projects/{project_id}/tasks/{task_key}/brief", response_class=PlainTextResponse)
def task_brief(project_id: uuid.UUID, task_key: str, db: Session = Depends(get_db)):
    """Markdown brief with the full trace a developer or tester needs for one task."""
    from app.i18n import localize_markdown
    project = get_project_or_404(project_id, db)
    return PlainTextResponse(localize_markdown(reports.build_task_brief(db, _task(db, project_id, task_key)),
                                               project.language), media_type="text/markdown; charset=utf-8")


# --- knowledge ------------------------------------------------------------------------

def _labels(db: Session, project_id: uuid.UUID) -> dict[uuid.UUID, dict]:
    labels: dict[uuid.UUID, dict] = {}
    for kind, model in (("requirement", Requirement), ("feature", Feature), ("story", UserStory), ("task", Task)):
        for row in db.execute(select(model.id, model.key, model.title).where(model.project_id == project_id)).all():
            labels[row.id] = {"type": kind, "id": row.id, "key": row.key, "title": row.title}
    for row in db.execute(select(Concept.id, Concept.name).where(Concept.project_id == project_id)).all():
        labels[row.id] = {"type": "concept", "id": row.id, "key": None, "title": row.name}
    return labels


@router.get("/projects/{project_id}/concepts")
def list_concepts(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """Glossary with how many items each concept connects."""
    get_project_or_404(project_id, db)
    concepts = db.scalars(select(Concept).where(Concept.project_id == project_id).order_by(Concept.name)).all()
    counts = Counter(db.scalars(select(TraceLink.source_id).where(TraceLink.project_id == project_id,
                                                                  TraceLink.source_type == "concept")).all())
    return [{"id": c.id, "name": c.name, "definition": c.definition, "linked_items": counts.get(c.id, 0)}
            for c in concepts]


@router.get("/projects/{project_id}/concepts/{concept_id}")
def concept_detail(project_id: uuid.UUID, concept_id: uuid.UUID, db: Session = Depends(get_db)):
    """Everything a concept touches, and the concepts that share those items."""
    concept = db.get(Concept, concept_id)
    if concept is None or concept.project_id != project_id:
        raise HTTPException(status_code=404, detail="Concept not found")
    labels = _labels(db, project_id)
    linked = db.scalars(select(TraceLink.target_id).where(TraceLink.source_id == concept.id)).all()
    co = Counter(db.scalars(select(TraceLink.source_id).where(
        TraceLink.source_type == "concept", TraceLink.target_id.in_(linked), TraceLink.source_id != concept.id)).all()) \
        if linked else Counter()
    grouped = defaultdict(list)
    for item_id in linked:
        if item_id in labels:
            grouped[labels[item_id]["type"]].append(labels[item_id])
    return {"id": concept.id, "name": concept.name, "definition": concept.definition,
            "linked": {k: sorted(v, key=lambda i: i["key"] or "") for k, v in grouped.items()},
            "related_concepts": [{"id": cid, "name": labels[cid]["title"], "shared_items": n}
                                 for cid, n in co.most_common() if cid in labels]}


@router.get("/projects/{project_id}/knowledge-graph")
def knowledge_graph(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """Nodes (requirements, features, stories, tasks, concepts) and typed edges for visualisation."""
    get_project_or_404(project_id, db)
    labels = _labels(db, project_id)
    edges = []
    for f in db.execute(select(Feature.id, Feature.requirement_id).where(Feature.project_id == project_id)).all():
        edges.append({"source": f.requirement_id, "target": f.id, "relation": "contains"})
    for s in db.execute(select(UserStory.id, UserStory.feature_id).where(UserStory.project_id == project_id)).all():
        edges.append({"source": s.feature_id, "target": s.id, "relation": "contains"})
    for t in db.execute(select(Task.id, Task.story_id).where(Task.project_id == project_id)).all():
        edges.append({"source": t.story_id, "target": t.id, "relation": "contains"})
    task_ids = [i for i, label in labels.items() if label["type"] == "task"]
    if task_ids:
        for d in db.scalars(select(TaskDependency).where(TaskDependency.task_id.in_(task_ids))).all():
            edges.append({"source": d.task_id, "target": d.depends_on_id, "relation": "depends_on"})
    for link in db.scalars(select(TraceLink).where(TraceLink.project_id == project_id)).all():
        edges.append({"source": link.source_id, "target": link.target_id, "relation": link.relation,
                      "rationale": link.rationale})
    return {"nodes": list(labels.values()), "edges": edges}


@router.get("/projects/{project_id}/traceability")
def project_traceability(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """Requirement -> feature -> story -> tasks/tests coverage, with gaps (missing UX, tests, tasks)."""
    get_project_or_404(project_id, db)
    return reports.traceability(db, project_id)


# --- reports --------------------------------------------------------------------------

@router.get("/projects/{project_id}/reports", response_model=list[ReportSummary])
def list_reports(project_id: uuid.UUID, db: Session = Depends(get_db)):
    get_project_or_404(project_id, db)
    return db.scalars(select(Report).where(Report.project_id == project_id).order_by(Report.created_at.desc())).all()


@router.get("/reports/{report_id}", response_class=PlainTextResponse)
def get_report(report_id: uuid.UUID, db: Session = Depends(get_db)):
    report = db.get(Report, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    return PlainTextResponse(report.content_markdown, media_type="text/markdown; charset=utf-8")


# --- models -----------------------------------------------------------------------------

@router.get("/llm/models")
def llm_models():
    """Models you can choose per analysis or per agent, and what each agent uses by default."""
    from app.agents.deliverable_specs import DELIVERABLE_AGENTS
    from app.agents.inception_specs import INCEPTION_PIPELINE

    import os

    from app.core.config import settings
    from app.llm.catalog import AGENT_CLIS, bridge_status
    installed = ollama_models()
    bridge = bridge_status()
    from app.agents.design_specs import GRAPHIC_DESIGNER, TASK_UX_DESIGNER, UI_DESIGNER
    from app.agents.plan_specs import PLAN_PIPELINE
    from app.agents.dev_specs import DEV_AGENT_SPECS
    from app.agents.quality_specs import REVIEWERS, TESTER, UX_REVIEWER
    SPRINT_QUALITY = [*REVIEWERS, UX_REVIEWER, TESTER]
    agents = [*INCEPTION_PIPELINE, *PIPELINE, *PLAN_PIPELINE, GRAPHIC_DESIGNER, TASK_UX_DESIGNER, UI_DESIGNER,
              *DELIVERABLE_AGENTS, *DEV_AGENT_SPECS, *SPRINT_QUALITY]
    agents = list({a.key: a for a in agents}.values())
    return {"cloud": [{"provider": "anthropic", **m} for m in CLOUD_MODELS],
            "cloud_configured": bool(settings.llm_cloud_api_key or os.environ.get("ANTHROPIC_API_KEY")),
            "local": {"provider": "ollama", "reachable": installed is not None, "models": installed or []},
            "agent_cli": {"provider": "agent_cli", "reachable": bridge["reachable"], "error": bridge["error"],
                          "agents": [{"key": key, "label": spec["label"], "notes": spec["notes"],
                                      "effort": bool(spec.get("effort")),
                                      "installed": bridge["agents"].get(key, {}).get("installed", False),
                                      "version": bridge["agents"].get(key, {}).get("version"),
                                      "models": [{"model": f"{key}:{m}" if m else key, "label": label, "tier": m or None}
                                                 for m, label in spec["models"]]}
                                     for key, spec in AGENT_CLIS.items()]},
            "efforts": EFFORTS,
            "defaults": {spec.key: default_choice(spec.key).model_dump() for spec in agents}}


# --- history ----------------------------------------------------------------------------

def _agent_run_summary(r: AgentRun) -> dict:
    return {"id": r.id, "agent_key": r.agent_key, "workflow_run_id": r.workflow_run_id, "status": r.status,
            "provider": r.model_provider, "model": r.model_name, "prompt_version": r.prompt_version,
            "attempts": r.attempts, "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
            "error": r.error_message, "started_at": r.started_at, "finished_at": r.finished_at}


@router.get("/projects/{project_id}/agent-runs")
def list_agent_runs(project_id: uuid.UUID, agent_key: str | None = None, workflow_run_id: uuid.UUID | None = None,
                    model: str | None = None, limit: int = Query(default=100, ge=1, le=500),
                    db: Session = Depends(get_db)):
    """Every agent run in the project, newest first; filter by agent, workflow run, or model."""
    get_project_or_404(project_id, db)
    statement = select(AgentRun).where(AgentRun.project_id == project_id)
    if agent_key:
        statement = statement.where(AgentRun.agent_key == agent_key)
    if workflow_run_id:
        statement = statement.where(AgentRun.workflow_run_id == workflow_run_id)
    if model:
        statement = statement.where(AgentRun.model_name == model)
    return [_agent_run_summary(r) for r in db.scalars(statement.order_by(AgentRun.created_at.desc()).limit(limit)).all()]


@router.get("/agent-runs/{agent_run_id}")
def get_agent_run(agent_run_id: uuid.UUID, db: Session = Depends(get_db)):
    """One agent run with every attempt: the exact system prompt and input, raw and parsed output, problems."""
    run = db.get(AgentRun, agent_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Agent run not found")
    attempts = db.scalars(select(AgentRunAttempt).where(AgentRunAttempt.agent_run_id == run.id)
                          .order_by(AgentRunAttempt.attempt)).all()
    return {**_agent_run_summary(run), "model_choice": (run.input_payload or {}).get("model_choice"),
            "output": (run.output_payload or {}).get("output"), "warnings": (run.output_payload or {}).get("warnings", []),
            "attempts": [{"attempt": a.attempt, "provider": a.provider, "model": a.model, "effort": a.effort,
                          "system_prompt": a.system_prompt, "user_message": a.user_message, "raw_output": a.raw_output,
                          "parsed_output": a.parsed_output, "problems": a.problems, "error": a.error,
                          "input_tokens": a.input_tokens, "output_tokens": a.output_tokens,
                          "duration_ms": a.duration_ms, "execution": a.execution, "created_at": a.created_at}
                         for a in attempts]}


@router.get("/projects/{project_id}/requirements/{requirement_ref}/history")
def requirement_history(project_id: uuid.UUID, requirement_ref: str, db: Session = Depends(get_db)):
    """Timeline of everything done for a requirement: analyses (with each agent's run), decisions, deliverables."""
    requirement = _requirement(db, project_id, requirement_ref)
    runs = db.scalars(select(WorkflowRun).where(
        WorkflowRun.project_id == project_id,
        WorkflowRun.state_snapshot["requirement_id"].as_string() == str(requirement.id))
        .order_by(WorkflowRun.created_at)).all()
    timeline = []
    for run in runs:
        agent_runs = db.scalars(select(AgentRun).where(AgentRun.workflow_run_id == run.id)
                                .order_by(AgentRun.created_at)).all()
        approval = db.scalar(select(Approval).where(Approval.workflow_run_id == run.id))
        timeline.append({
            "workflow_run_id": run.id, "type": run.workflow_type, "status": run.status, "created_at": run.created_at,
            "feedback": run.state_snapshot.get("feedback"), "models": run.state_snapshot.get("models") or {},
            "deliverable_types": run.state_snapshot.get("types"),
            "agent_runs": [_agent_run_summary(r) for r in agent_runs],
            "input_tokens": sum(r.input_tokens or 0 for r in agent_runs),
            "output_tokens": sum(r.output_tokens or 0 for r in agent_runs),
            "decision": None if approval is None or approval.status == "pending" else {
                "status": approval.status, "comment": approval.decision, "by": approval.decided_by,
                "at": approval.decided_at},
        })
    return {"requirement": {"id": requirement.id, "key": requirement.key, "title": requirement.title,
                            "analysis_status": requirement.analysis_status},
            "timeline": timeline}


# --- guide and agent impact ------------------------------------------------------------------------

@router.get("/guide")
def guide(lang: Literal["en", "ar"] = "en", db: Session = Depends(get_db)):
    """How the base project works for projects: getting started, task stages, each agent's role and effect."""
    from app import guide as guide_content

    return guide_content.build_localized(db, lang)


@router.get("/projects/{project_id}/requirements/{requirement_ref}/impact")
def agent_impact(project_id: uuid.UUID, requirement_ref: str, lang: str = "en", db: Session = Depends(get_db)):
    """What each agent contributed to this requirement in its latest analysis, with the model and skills it used."""
    from app import guide as guide_content

    requirement = _requirement(db, project_id, requirement_ref)
    run = db.scalar(select(WorkflowRun).where(
        WorkflowRun.workflow_type == analysis.WORKFLOW_TYPE,
        WorkflowRun.state_snapshot["requirement_id"].as_string() == str(requirement.id))
        .order_by(WorkflowRun.created_at.desc()))
    if run is None:
        raise HTTPException(status_code=409, detail=f"{requirement.key} has not been analysed yet")
    who = provenance.for_workflow(db, run.id)
    outputs = run.state_snapshot.get("outputs", {})
    warnings = run.state_snapshot.get("warnings", {})
    agents = []
    for spec in PIPELINE:
        info = who.get(spec.key)
        agents.append({"agent_key": spec.key, "agent": spec.display_name,
                       "done": spec.key in outputs,
                       "effect": guide_content.IMPACT_AR[spec.key][1] if lang == "ar" else guide_content.IMPACT[spec.key]["impact"],
                       "contributions": guide_content.contributions(spec.key, outputs[spec.key]) if spec.key in outputs else [],
                       "model": info["model"] if info else None, "simulated": info["simulated"] if info else False,
                       "effort": info["effort"] if info else None, "skills": info["skills"] if info else [],
                       "agent_run_id": info["agent_run_id"] if info else None,
                       "warnings": warnings.get(spec.key, [])})
    return {"requirement_key": requirement.key, "workflow_run_id": run.id, "status": run.status,
            "feedback": run.state_snapshot.get("feedback"), "agents": agents}
