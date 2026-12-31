"""Requirement-analysis workflow.

    requirement -> Product Owner -> Business Analyst -> UX Designer -> Solution Architect
                -> QA Engineer -> Scrum Master -> save draft backlog + links + report
                -> human approval (approve / request changes / reject)

Each agent's output is checkpointed in workflow_runs.state_snapshot, so a failed or interrupted
run resumes from the first agent that has not finished.

Requirements of a project are analysed one at a time: a new analysis waits as `pending` (run `queued`) until the one in
progress (`analyzing`) finishes, fails or is stopped; then the next pending one starts, in the order they were asked
for. A pending analysis can be cancelled; the one in progress can be stopped; "stop all" does both.
"""
import json
import logging
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.agents import schemas, validation
from app.agents.runner import AgentFailed, run_agent
from app.agents.specs import PIPELINE, AgentSpec
from app.core.config import settings
from app.llm.catalog import ModelSelection
from app.db.session import SessionLocal
from app.models.agent import AgentRun
from app.models.backlog import (AcceptanceCriterion, Concept, Feature, Report, Sprint, Task, TaskDependency,
                                TestScenario, TaskEvent, TraceLink, UserStory, UxSpec)
from app.models.project import Project, Requirement
from app.models.workflow import Approval, WorkflowRun
from app.services import console, knowledge, project_files, questions, reports, stopping
from app.services.audit import record_audit

logger = logging.getLogger(__name__)
WORKFLOW_TYPE = "requirement_analysis"
ACTIVE_STATUSES = ("queued", "running", "awaiting_approval")
_executor = ThreadPoolExecutor(max_workers=settings.analysis_max_concurrent, thread_name_prefix="analysis")


# --- starting and resuming --------------------------------------------------

def start_analysis(db: Session, requirement: Requirement, actor: str, feedback: str | None = None,
                   previous_run: WorkflowRun | None = None, models: ModelSelection | None = None,
                   reuse: dict | None = None, rerun_agent: str | None = None) -> WorkflowRun:
    """Queue an analysis. `reuse`: outputs of agents kept from `previous_run` (they do not run again);
    `rerun_agent`: the one agent run again on its own."""
    from app.services import first_version
    first_version.require(db.get(Project, requirement.project_id), "analyse the requirements")
    active = db.scalar(select(WorkflowRun).where(
        WorkflowRun.workflow_type == WORKFLOW_TYPE, WorkflowRun.status.in_(ACTIVE_STATUSES),
        WorkflowRun.state_snapshot["requirement_id"].as_string() == str(requirement.id)))
    if active is not None:
        raise HTTPException(status_code=409, detail=f"Requirement {requirement.key} already has an analysis in progress")
    if models is None and previous_run is not None:  # a re-analysis keeps the models chosen before
        models = ModelSelection.model_validate(previous_run.state_snapshot.get("models") or {})
    state = {"requirement_id": str(requirement.id), "actor": actor, "feedback": feedback,
             "models": (models or ModelSelection()).model_dump(mode="json"),
             "previous_run_id": str(previous_run.id) if previous_run else None, "outputs": {}, "warnings": {},
             "answers": questions.carried(previous_run)}
    revises = (previous_run.state_snapshot.get("revises_run_id") if previous_run else None)
    if previous_run is not None and previous_run.status == "approved":
        revises = str(previous_run.id)  # a revision of an approved analysis: its backlog stays until this one is approved
    if revises:
        state["revises_run_id"] = revises  # cancelling or rejecting the revision leaves the approved analysis in force
    if reuse:
        state["outputs"] = dict(reuse)
        state["warnings"] = {k: v for k, v in (previous_run.state_snapshot.get("warnings") or {}).items() if k in reuse}
        state["reused"] = {k: (previous_run.state_snapshot.get("reused") or {}).get(k) or str(previous_run.id) for k in reuse}
        state["skipped"] = [k for k in (previous_run.state_snapshot.get("skipped") or []) if k in reuse]
        state["skipped_reused"] = {k: v for k, v in (previous_run.state_snapshot.get("skipped_reused") or {}).items()
                                   if k in reuse}
        state["rerun_agent"] = rerun_agent
    state["skip"] = skipped_agents(db.get(Project, requirement.project_id), models, rerun_agent)
    state["status_before"] = "approved" if state.get("revises_run_id") else (
        requirement.analysis_status if requirement.analysis_status not in ("analyzing", "pending") else "not_analyzed")
    run = WorkflowRun(project_id=requirement.project_id, workflow_type=WORKFLOW_TYPE, status="queued",
                      current_step="queued", state_snapshot=state)
    db.add(run)
    requirement.analysis_status = "pending"
    db.flush()
    record_audit(db, actor=actor, action="analysis.started", entity_type="requirement", entity_id=requirement.id,
                 project_id=requirement.project_id, after={"workflow_run_id": str(run.id), "feedback": feedback,
                                                           "models": state["models"]})
    db.commit()
    dispatch(requirement.project_id)
    db.refresh(run)
    return run


# --- the queue: one analysis at a time per project -------------------------------------------------------------

_queue_lock = threading.Lock()


def _open_runs(db: Session, project_id: uuid.UUID) -> list[WorkflowRun]:
    return list(db.scalars(select(WorkflowRun).where(WorkflowRun.project_id == project_id,
                                                     WorkflowRun.workflow_type == WORKFLOW_TYPE,
                                                     WorkflowRun.status.in_(("queued", "running")))
                           .order_by(WorkflowRun.created_at)).all())


def _in_progress(run: WorkflowRun) -> bool:
    return run.status == "running" or bool(run.state_snapshot.get("dispatched"))


def dispatch(project_id: uuid.UUID) -> None:
    """Start the next pending analysis of the project when none is in progress."""
    with _queue_lock, SessionLocal() as db:
        runs = _open_runs(db, project_id)
        if any(_in_progress(r) for r in runs):
            return
        nxt = next((r for r in runs if r.status == "queued"), None)
        if nxt is None:
            return
        nxt.state_snapshot = {**nxt.state_snapshot, "dispatched": True}
        db.get(Requirement, uuid.UUID(nxt.state_snapshot["requirement_id"])).analysis_status = "analyzing"
        db.commit()
        run_id = nxt.id
    _executor.submit(run_pipeline, run_id)


def queue(db: Session, project_id: uuid.UUID) -> dict[str, dict]:
    """requirement id -> {"state": "in_progress" | "pending", "position": n} for open analyses."""
    result, position = {}, 0
    for run in _open_runs(db, project_id):
        if _in_progress(run):
            result[run.state_snapshot["requirement_id"]] = {"state": "in_progress", "position": 0,
                                                            "workflow_run_id": str(run.id), "step": run.current_step}
        else:
            position += 1
            result[run.state_snapshot["requirement_id"]] = {"state": "pending", "position": position,
                                                            "workflow_run_id": str(run.id)}
    return result


RERUNNABLE = ("awaiting_approval", "failed", "cancelled", "approved")


def rerun_agent(db: Session, run: WorkflowRun, agent_key: str, actor: str, choice=None) -> WorkflowRun:
    """Run one agent of a requirement's analysis again, on its own: every other agent's output is kept as it is. The
    analysis it replaces is closed (a waiting approval is superseded and its draft backlog discarded); the new one
    goes through the queue and, when the agent finishes, is saved and waits for your decision as usual."""
    from app.services.inception import with_model
    keys = [spec.key for spec in PIPELINE]
    if agent_key not in keys:
        raise HTTPException(status_code=422, detail=f"agent_key must be one of {', '.join(keys)}")
    if run.status not in RERUNNABLE:
        raise HTTPException(status_code=409, detail="A single agent can be rerun when the analysis waits for your "
                                                    "decision, failed, or was cancelled")
    requirement = db.get(Requirement, uuid.UUID(run.state_snapshot["requirement_id"]))
    newer = db.scalar(select(WorkflowRun).where(
        WorkflowRun.workflow_type == WORKFLOW_TYPE, WorkflowRun.id != run.id, WorkflowRun.created_at > run.created_at,
        WorkflowRun.status.in_(("queued", "running", "awaiting_approval", "approved")),
        WorkflowRun.state_snapshot["requirement_id"].as_string() == str(requirement.id)))
    if newer is not None:
        raise HTTPException(status_code=409, detail=f"{requirement.key} has a newer analysis; rerun from that one")
    reuse = {k: v for k, v in (run.state_snapshot.get("outputs") or {}).items() if k != agent_key}
    revision = run.status == "approved" or bool(run.state_snapshot.get("revises_run_id"))
    if run.status == "awaiting_approval":
        approval = db.scalar(select(Approval).where(Approval.workflow_run_id == run.id, Approval.status == "pending"))
        if approval is not None:
            approval.status, approval.decided_by = "superseded", actor
            approval.decided_at = datetime.now(timezone.utc)
            approval.decision = f"Replaced: {agent_key} rerun on its own"
        _discard_drafts(db, run)
    if run.status != "approved":  # an approved analysis stays in force until its revision is approved
        run.status, run.current_step = "superseded", "done"
    requirement.analysis_status = "approved" if revision else "not_analyzed"
    record_audit(db, actor=actor, action="analysis.agent_rerun", entity_type="requirement", entity_id=requirement.id,
                 project_id=run.project_id, after={"workflow_run_id": str(run.id), "agent": agent_key,
                                                   "kept": sorted(reuse), "choice": choice.model_dump() if choice else None})
    db.commit()
    models = ModelSelection.model_validate(with_model(run.state_snapshot, agent_key, choice).get("models") or {})
    return start_analysis(db, requirement, actor, previous_run=run, models=models, reuse=reuse, rerun_agent=agent_key)


def card_summaries(db: Session, project_id: uuid.UUID) -> dict[str, dict]:
    """requirement id -> what its card shows: the queue position or the agent at work, and once the analysis has
    finished, its result (backlog counts, points, summary, open questions, models, tokens, time)."""
    names = {spec.key: spec.display_name for spec in PIPELINE}
    waiting = queue(db, project_id)
    latest: dict[str, WorkflowRun] = {}
    for run in db.scalars(select(WorkflowRun).where(WorkflowRun.project_id == project_id,
                                                    WorkflowRun.workflow_type == WORKFLOW_TYPE)
                          .order_by(WorkflowRun.created_at)).all():
        latest[run.state_snapshot.get("requirement_id")] = run
    cards = {}
    for requirement_id, run in latest.items():
        state = run.state_snapshot or {}
        info = {"workflow_run_id": str(run.id), "status": run.status, **waiting.get(requirement_id, {}),
                "steps_done": len(state.get("outputs", {})), "steps": len(PIPELINE),
                "error": state.get("error") if run.status in ("failed", "cancelled") else None}
        if info.get("state") == "in_progress":
            info["agent"] = names.get(run.current_step, run.current_step)
        if run.status in ("awaiting_approval", "approved"):
            approval = db.scalar(select(Approval).where(Approval.workflow_run_id == run.id))
            features = db.scalars(select(Feature).where(Feature.workflow_run_id == run.id)).all()
            agent_runs = db.scalars(select(AgentRun).where(AgentRun.workflow_run_id == run.id)).all()
            po, ba = state.get("outputs", {}).get("product_owner") or {}, state.get("outputs", {}).get("business_analyst") or {}
            started = min((a.started_at for a in agent_runs if a.started_at), default=None)
            ended = max((a.finished_at for a in agent_runs if a.finished_at), default=None)
            info["result"] = {**{k: v for k, v in (approval.requested_data if approval else {}).items()
                                 if k in ("features", "stories", "tasks", "test_scenarios", "ux_specs")},
                              "points": sum(t.estimate_points for f in features for s in f.stories for t in s.tasks),
                              "summary": po.get("summary"), "open_questions": len(po.get("open_questions", [])),
                              "gaps": len(ba.get("gaps", [])),
                              "models": sorted({a.model_name for a in agent_runs if a.model_name}),
                              "tokens": sum((a.input_tokens or 0) + (a.output_tokens or 0) for a in agent_runs),
                              "seconds": int((ended - started).total_seconds()) if started and ended else None,
                              "report_id": str(approval.requested_data.get("report_id")) if approval else None,
                              "decision": approval.status if approval else None}
        cards[requirement_id] = info
    return cards


def _cancel(db: Session, run: WorkflowRun, actor: str) -> str:
    """Cancel an analysis that has not started; the requirement goes back to where it was."""
    requirement = db.get(Requirement, uuid.UUID(run.state_snapshot["requirement_id"]))
    run.status, run.current_step = "cancelled", "done"
    run.state_snapshot = {**run.state_snapshot, "error": f"Cancelled by {actor} before it started"}
    requirement.analysis_status = run.state_snapshot.get("status_before") or "not_analyzed"
    record_audit(db, actor=actor, action="analysis.cancelled", entity_type="requirement", entity_id=requirement.id,
                 project_id=run.project_id, after={"workflow_run_id": str(run.id)})
    return requirement.key


def stop_run(db: Session, run: WorkflowRun, actor: str) -> str:
    """Stop one requirement's analysis: cancel it when pending, stop its agent when in progress."""
    with _queue_lock:
        db.refresh(run)
        if run.status not in ("queued", "running"):
            raise HTTPException(status_code=409, detail="Only a pending or running analysis can be stopped")
        if not _in_progress(run):
            _cancel(db, run, actor)
            db.commit()
            return "cancelled"
    _stop_running(db, run, actor)
    return "stopping"


def _stop_running(db: Session, run: WorkflowRun, actor: str) -> None:
    stopping.request(run.id, actor)
    running = db.scalar(select(AgentRun).where(AgentRun.workflow_run_id == run.id, AgentRun.status == "running")
                        .order_by(AgentRun.created_at.desc()))
    if running is not None and running.model_provider == "agent_cli":
        stopping.cancel_bridge_call(str(running.id))
    record_audit(db, actor=actor, action="analysis.stop_requested", entity_type="workflow_run", entity_id=run.id,
                 project_id=run.project_id, after={"agent": running.agent_key if running else None})
    db.commit()


def stop_all(db: Session, project_id: uuid.UUID, actor: str) -> dict:
    """Stop the whole analysis process of a project: cancel every pending analysis, stop the one in progress."""
    with _queue_lock:
        runs = _open_runs(db, project_id)
        cancelled = [_cancel(db, r, actor) for r in runs if not _in_progress(r)]
        db.commit()
        active = [r for r in runs if _in_progress(r)]
    stopped = []
    for run in active:
        _stop_running(db, run, actor)
        stopped.append(db.get(Requirement, uuid.UUID(run.state_snapshot["requirement_id"])).key)
    return {"cancelled": cancelled, "stopping": stopped}


QA_LEVELS = {
    "full": "",
    "light": ("Keep quality checks light: one or two scenarios per story, its main success path and its most likely "
              "failure. Do not add constraints, thresholds or non-functional requirements (performance, security, "
              "accessibility targets) the requirement and the owner did not ask for."),
    "functional": ("Only check that the requirement works: one scenario per story for its main success path, and a "
                   "failure scenario only where an acceptance criterion describes one. Add no criteria, rules or "
                   "constraints of your own."),
}


def analysis_options(project: Project) -> dict:
    options = project.analysis_options or {}
    from app.services import agent_work, testing_level
    return {"quality": options.get("quality", "light"), "skip": list(options.get("skip") or []),
            "testing": testing_level.level_of(project), "agent_work": agent_work.mode_of(project)}


def _earlier_output(db: Session, run: WorkflowRun, requirement: Requirement, agent_key: str) -> tuple | None:
    """A skipped agent's output from an earlier analysis of the requirement (the latest approved one first, then the
    latest one), when it really ran there (or its output was used there in the same way)."""
    runs = db.scalars(select(WorkflowRun).where(
        WorkflowRun.workflow_type == WORKFLOW_TYPE, WorkflowRun.id != run.id,
        WorkflowRun.state_snapshot["requirement_id"].as_string() == str(requirement.id))
        .order_by(WorkflowRun.created_at.desc())).all()
    for candidate in sorted(runs, key=lambda r: r.status not in ("approved", "superseded")):  # stable: newest first
        snap = candidate.state_snapshot or {}
        output = (snap.get("outputs") or {}).get(agent_key)
        if output is not None and agent_key not in (snap.get("skipped") or []):
            source = candidate
            origin = (snap.get("skipped_reused") or {}).get(agent_key) or (snap.get("reused") or {}).get(agent_key)
            if origin:  # it was itself carried over: point at the analysis where the agent ran
                source = db.get(WorkflowRun, uuid.UUID(origin)) or candidate
            return source, output
    return None


def skipped_agents(project: Project, models: ModelSelection | None, rerun_agent: str | None = None) -> list[str]:
    """The project's skipped agents, the QA Engineer when quality is off, and those skipped for this run. The Product
    Owner always runs, and so does an agent being rerun."""
    options = analysis_options(project)
    skip = set(options["skip"]) | set(models.skip if models else [])
    if options["quality"] == "off":
        skip.add("qa_tester")
    skip -= {"product_owner", rerun_agent}
    return [s.key for s in PIPELINE if s.key in skip]


def create_requirements(db: Session, project: Project, items: list[dict], actor: str,
                        source: str = "user") -> list[Requirement]:
    """New requirement cards R-n, numbered after the existing ones."""
    db.get(Project, project.id, with_for_update=True)
    numbers = [int(k.split("-")[1]) for k in db.scalars(select(Requirement.key).where(
        Requirement.project_id == project.id)).all() if k.split("-")[-1].isdigit()]
    next_number = max(numbers, default=0) + 1
    created = []
    for item in items:
        requirement = Requirement(project_id=project.id, key=f"R-{next_number}", title=item["title"].strip()[:250],
                                  description=item["description"].strip(), priority=item.get("priority", "medium"),
                                  source=source)
        db.add(requirement)
        db.flush()
        record_audit(db, actor=actor, action="requirement.created", entity_type="requirement", entity_id=requirement.id,
                     project_id=project.id, after={"key": requirement.key, "title": requirement.title, "source": source})
        created.append(requirement)
        next_number += 1
    db.commit()
    return created


def start_many(db: Session, requirements: list[Requirement], actor: str, models: ModelSelection | None = None) -> dict:
    """Analyse several requirements at once (same models). Those already approved or in progress are skipped."""
    started, skipped = [], []
    for requirement in requirements:
        if requirement.analysis_status == "approved":
            skipped.append({"key": requirement.key, "reason": "already approved"})
            continue
        try:
            run = start_analysis(db, requirement, actor, models=models)
            started.append({"key": requirement.key, "workflow_run_id": str(run.id)})
        except HTTPException as exc:
            db.rollback()
            skipped.append({"key": requirement.key, "reason": exc.detail})
    return {"started": started, "skipped": skipped}


def resume_analysis(db: Session, run: WorkflowRun, actor: str, agent_key: str | None = None, choice=None) -> WorkflowRun:
    """Continue from the first agent without an output; `choice` switches that agent's model (retry another model)."""
    if run.status != "failed":
        raise HTTPException(status_code=409, detail="Only failed or stopped analyses can be resumed")
    from app.services.inception import with_model
    run.status = "queued"
    run.state_snapshot = with_model(run.state_snapshot, agent_key, choice) | {"error": None, "stopped": None,
                                                                              "dispatched": False}
    requirement = db.get(Requirement, uuid.UUID(run.state_snapshot["requirement_id"]))
    requirement.analysis_status = "pending"
    record_audit(db, actor=actor, action="analysis.resumed", entity_type="workflow_run", entity_id=run.id,
                 project_id=run.project_id, after={"completed_steps": list(run.state_snapshot["outputs"])})
    db.commit()
    dispatch(run.project_id)
    db.refresh(run)
    return run


def recover_interrupted_analyses() -> int:
    with SessionLocal() as db:
        runs = db.scalars(select(WorkflowRun).where(WorkflowRun.workflow_type == WORKFLOW_TYPE,
                                                    WorkflowRun.status.in_(("queued", "running")))).all()
        waiting = {r.project_id for r in runs if not _in_progress(r)}
        runs = [r for r in runs if _in_progress(r)]  # pending ones keep waiting and start below
        for run in runs:
            run.status = "failed"
            run.state_snapshot = {**run.state_snapshot, "error": "Interrupted by a server restart; resume the analysis"}
            db.execute(update(Requirement).where(Requirement.id == uuid.UUID(run.state_snapshot["requirement_id"]))
                       .values(analysis_status="failed"))
        db.commit()
    for project_id in waiting:
        dispatch(project_id)
    return len(runs)


# --- context given to every agent -------------------------------------------

def project_journey(db: Session, project_id: uuid.UUID) -> str:
    """The Experience Designer's journey from the latest approved idea analysis, compact."""
    run = db.scalar(select(WorkflowRun).where(WorkflowRun.project_id == project_id,
                                              WorkflowRun.workflow_type == "project_inception",
                                              WorkflowRun.status == "approved").order_by(WorkflowRun.created_at.desc()))
    journey = (run.state_snapshot.get("outputs", {}).get("experience_designer") if run else None) or {}
    if not journey:
        return ""
    lines = [f"- Entry: {e['name']} ({e['who']}) -> {e['lands_on']}" for e in journey.get("entry_points", [])]
    lines += [f"- {s['ref']} {s['name']}: {s['purpose']}" for s in journey.get("screens", [])]
    lines += [f"- Flow {f['name']}: " + " -> ".join(st["screen_ref"] for st in f["steps"]) for f in journey.get("flows", [])]
    return "\n".join(lines)


def build_context(db: Session, requirement: Requirement, state: dict, agent_key: str | None = None) -> str:
    """Everything the agent needs. Only the agents before `agent_key` are included (a rerun agent does not see the
    outputs of the agents after it), as compact JSON shortened to fit the prompt budget."""
    project = db.get(Project, requirement.project_id)
    parts = [f"# Requirement {requirement.key}: {requirement.title}\n\n{requirement.description}",
             f"Priority given by the owner: {requirement.priority}"]
    project_lines = [f"# Project: {project.name}"]
    if project.description:
        project_lines.append(project.description)
    from app.services.inception import SCOPE_FIELDS
    for key, label in SCOPE_FIELDS:
        items = (project.brief or {}).get(key) or []
        if items:
            project_lines.append(f"{label} (from the owner's brief):\n" + "\n".join(f"- {i}" for i in items))
    metadata = project.source_metadata or {}
    if project.import_status == "ready":
        project_lines.append(f"Existing codebase imported ({project.source_type}); languages: "
                             f"{', '.join(metadata.get('detected_languages', [])) or 'unknown'}; "
                             f"{metadata.get('file_count', 0)} files.")
        if metadata.get("readme_excerpt"):
            project_lines.append("README excerpt:\n" + metadata["readme_excerpt"][:3000])
    parts.append("\n".join(project_lines))
    from app.services import stacks
    if technology := stacks.project_context(project):
        parts.append(technology)
    from app.services import project_knowledge, sub_projects
    if known := project_knowledge.context(db, project.id, "planner"):
        parts.append(known)
    parts.append(sub_projects.context(project))

    concepts = db.scalars(select(Concept).where(Concept.project_id == project.id).order_by(Concept.name).limit(150)).all()
    parts.append("# Project glossary (existing concepts)\n" + (
        "\n".join(f"- {c.name}: {c.definition}" for c in concepts) or "(empty)"))
    others = db.scalars(select(Requirement).where(Requirement.project_id == project.id, Requirement.id != requirement.id)
                        .order_by(Requirement.created_at).limit(150)).all()
    parts.append("# Other requirements in this project\n" + (
        "\n".join(f"- {r.key}: {r.title} — {r.description[:120]}" for r in others) or "(none)"))
    journey = project_journey(db, project.id)
    if journey:
        parts.append("# Project journey from the idea analysis (entry points, screens and flows; reuse these screen "
                     "names and refs in the UX)\n" + journey)
    answered = questions.context_section(state.get("answers") or [])
    if answered:
        parts.append("\n".join(answered).strip())
    if state.get("feedback"):
        parts.append("# Feedback from the project owner on the previous analysis (address all of it)\n"
                     + state["feedback"])
    if state.get("revises_run_id") and agent_key in ("product_owner", "scrum_master"):
        current = _approved_backlog_lines(db, uuid.UUID(state["revises_run_id"]), tasks=agent_key == "scrum_master")
        if current:
            parts.append("# The approved backlog of this requirement, which this re-analysis revises\n"
                         "Keep the exact title of every epic, story and task that stays the same (it is then updated in "
                         "place and keeps its key, designs and sprint); change, add or drop items as the analysis needs.\n"
                         + "\n".join(current))
    from app.agents import context
    keys = [s.key for s in PIPELINE]
    before = keys[:keys.index(agent_key)] if agent_key in keys else keys
    skipped = set(state.get("skipped") or [])
    carried = state.get("skipped_reused") or {}
    earlier = [(s.display_name + (" (skipped this time: its output from an earlier analysis of this requirement)"
                                  if s.key in carried else ""),
                context.digest(s.key, state["outputs"][s.key], agent_key)) for s in PIPELINE
               if s.key in before and s.key in state["outputs"] and s.key not in skipped]
    if skipped & set(before):
        parts.append("# Skipped agents (not run for this analysis; do not expect their output)\n"
                     + ", ".join(s.display_name for s in PIPELINE if s.key in skipped & set(before)))
    from app.services import testing_level  # (the project's testing level decides how many scenarios)
    level = testing_level.ANALYSIS_QA[testing_level.level_of(project)]
    if agent_key == "qa_tester" and QA_LEVELS.get(level):
        parts.append(f"# Quality level chosen by the owner: {level}\n{QA_LEVELS[level]}")
    if agent_key == "qa_tester" and (rules := testing_level.qa_section(project, db).strip()):
        parts.append(rules)
    room = context.budget() - sum(len(p) for p in parts) - 2000
    parts += context.json_sections(earlier, max(room, 1000))
    from app.i18n import language_line
    return language_line(project.language) + "\n\n".join(parts) + "\n\nProduce your output now."


def _validator(spec: AgentSpec, db: Session, requirement: Requirement, state: dict):
    po = state["outputs"].get("product_owner")
    stories = set(validation.story_refs(schemas.ProductOwnerOutput.model_validate(po))) if po else set()
    if spec.key == "product_owner":
        return validation.check_product_owner
    if spec.key == "business_analyst":
        keys = set(db.scalars(select(Requirement.key).where(Requirement.project_id == requirement.project_id,
                                                            Requirement.id != requirement.id)).all())
        return lambda out: validation.check_business_analyst(out, stories, keys)
    checks = {"ux_designer": validation.check_ux_designer, "solution_architect": validation.check_architect,
              "qa_tester": validation.check_qa, "scrum_master": validation.check_scrum_master}
    return lambda out: checks[spec.key](out, stories)


# --- the pipeline ------------------------------------------------------------

def run_pipeline(run_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        run = db.get(WorkflowRun, run_id)
        requirement = db.get(Requirement, uuid.UUID(run.state_snapshot["requirement_id"]))
        actor = run.state_snapshot.get("actor", "system")
        try:
            run.status = "running"
            db.commit()
            models = ModelSelection.model_validate(run.state_snapshot.get("models") or {})
            from app.agents import context as agent_context
            for spec in PIPELINE:
                state = run.state_snapshot
                if spec.key in state["outputs"]:
                    continue  # checkpoint: finished in an earlier attempt
                if spec.key in (state.get("skip") or []):
                    earlier = _earlier_output(db, run, requirement, spec.key)
                    if earlier is not None:  # its output from an earlier analysis goes on to the next agents
                        source, output = earlier
                        run.state_snapshot = {**state, "outputs": {**state["outputs"], spec.key: output},
                                              "skipped_reused": {**(state.get("skipped_reused") or {}),
                                                                 spec.key: str(source.id)}}
                        db.commit()
                        console.write(run.id, "info", f"⏭ {spec.display_name} skipped: its output from an earlier "
                                      f"analysis ({source.created_at:%Y-%m-%d %H:%M}) is used", spec.key)
                        continue
                    run.state_snapshot = {**state, "outputs": {**state["outputs"],
                                                               spec.key: agent_context.empty_output(spec.output_type)},
                                          "skipped": sorted({*(state.get("skipped") or []), spec.key})}
                    db.commit()
                    console.write(run.id, "info", f"⏭ {spec.display_name} skipped (chosen for this project or run); "
                                  "no earlier output to use", spec.key)
                    continue
                stopping.check(run.id, spec.key)
                run.current_step = spec.key
                db.commit()
                from app.llm import reading  # on Claude Code: it reads the project's shared context itself
                read_path, read_note = reading.for_planning(db, db.get(Project, run.project_id), spec.key,
                                                            models.choice_for(spec.key))
                with reading.project_folder(read_path):
                    output, warnings = run_agent(
                        db, spec, project_id=run.project_id, workflow_run_id=run.id,
                        user_message=build_context(db, requirement, state, spec.key) + read_note,
                        validate=_validator(spec, db, requirement, state), choice=models.choice_for(spec.key))
                stopping.check(run.id, spec.key)  # stopped while it ran: its answer is not used
                run.state_snapshot = {**state, "outputs": {**state["outputs"], spec.key: output.model_dump(mode="json")},
                                      "warnings": {**state["warnings"], spec.key: warnings}}
                db.commit()
            run.current_step = "saving"
            db.commit()
            _persist_backlog(db, run, requirement)
            report = reports.save_requirement_report(db, run, requirement)
            approval = Approval(project_id=run.project_id, workflow_run_id=run.id, approval_type="REQUIREMENT_ANALYSIS",
                                requested_by="analysis_workflow", status="pending",
                                requested_data={"requirement_key": requirement.key, "report_id": str(report.id),
                                                **_counts(db, run)})
            db.add(approval)
            run.status = "awaiting_approval"
            run.current_step = "human_approval"
            requirement.analysis_status = "awaiting_approval"
            record_audit(db, actor=actor, action="analysis.completed", entity_type="requirement",
                         entity_id=requirement.id, project_id=run.project_id,
                         after={"workflow_run_id": str(run.id), **_counts(db, run)})
            db.commit()
        except Exception as exc:  # noqa: BLE001 - every failure is recorded on the run
            db.rollback()
            if isinstance(exc, stopping.Stopped):
                message = "Stopped"
            elif isinstance(exc, AgentFailed):
                message = f"{exc.agent_key} failed: {exc.message}"
            else:
                logger.exception("Analysis %s failed", run_id)
                message = "Unexpected error while saving the analysis; see server logs"
            run = db.get(WorkflowRun, run_id)
            message = stopping.stopped_message(db, run, exc, message) or message
            run.status = "failed"
            run.state_snapshot = {**run.state_snapshot, "error": message}
            db.get(Requirement, requirement.id).analysis_status = "approved" if run.state_snapshot.get(
                "revises_run_id") else "failed"  # a failed revision leaves the approved analysis in force
            record_audit(db, actor=actor, action="analysis.failed", entity_type="requirement", entity_id=requirement.id,
                         project_id=run.project_id, after={"workflow_run_id": str(run.id), "error": message})
            db.commit()
        project_id = run.project_id
    dispatch(project_id)  # the next pending requirement
    project_files.sync_quietly(project_id)


def _counts(db: Session, run: WorkflowRun) -> dict:
    features = db.scalars(select(Feature).where(Feature.workflow_run_id == run.id)).all()
    stories = [s for f in features for s in f.stories]
    return {"features": len(features), "stories": len(stories),
            "tasks": sum(len(s.tasks) for s in stories),
            "test_scenarios": sum(len(s.test_scenarios) for s in stories),
            "ux_specs": sum(1 for s in stories if s.ux_spec is not None)}


def _next_number(db: Session, model, project_id: uuid.UUID, prefix: str) -> int:
    """Next key number. Keys of discarded drafts (kept in earlier runs' ref maps and reports) are never reused."""
    keys = list(db.scalars(select(model.key).where(model.project_id == project_id)).all())
    for snapshot in db.scalars(select(WorkflowRun.state_snapshot).where(
            WorkflowRun.project_id == project_id, WorkflowRun.workflow_type == WORKFLOW_TYPE)).all():
        keys += (snapshot or {}).get("ref_map", {}).values()
    numbers = [int(m.group(1)) for k in keys if (m := re.fullmatch(rf"{prefix}-(\d+)", k))]
    return max(numbers, default=0) + 1


def _persist_backlog(db: Session, run: WorkflowRun, requirement: Requirement) -> None:
    """Turn the agents' outputs into draft backlog rows with permanent keys and links."""
    db.get(Project, run.project_id, with_for_update=True)  # serialize key allocation per project
    out = run.state_snapshot["outputs"]
    po = schemas.ProductOwnerOutput.model_validate(out["product_owner"])
    ba = schemas.BusinessAnalystOutput.model_validate(out["business_analyst"])
    ux = schemas.UxDesignerOutput.model_validate(out["ux_designer"])
    qa = schemas.QaOutput.model_validate(out["qa_tester"])
    sm = schemas.ScrumMasterOutput.model_validate(out["scrum_master"])
    pid, created_by = run.project_id, f"run:{run.id}"
    # Provenance: which agent run (agent + model + skills) produced each item.
    by_agent = {r.agent_key: r.id for r in db.scalars(select(AgentRun).where(
        AgentRun.workflow_run_id == run.id, AgentRun.status == "succeeded").order_by(AgentRun.created_at)).all()}

    next_feature, next_story, next_task = (_next_number(db, m, pid, p)
                                           for m, p in ((Feature, "F"), (UserStory, "S"), (Task, "T")))
    ref_map: dict[str, str] = {}
    stories: dict[str, UserStory] = {}
    items_for_mentions: list[tuple[str, uuid.UUID, str]] = [
        ("requirement", requirement.id, f"{requirement.title} {requirement.description}")]

    for feature_draft in po.features:
        feature = Feature(project_id=pid, requirement_id=requirement.id, workflow_run_id=run.id,
                          key=f"F-{next_feature}", title=feature_draft.title, description=feature_draft.description,
                          business_value=feature_draft.business_value, priority=feature_draft.priority,
                          source_agent_run_id=by_agent.get("product_owner"))
        next_feature += 1
        db.add(feature)
        ref_map[feature_draft.ref] = feature.key
        for position, story_draft in enumerate(feature_draft.stories):
            story = UserStory(project_id=pid, key=f"S-{next_story}", position=position, title=story_draft.title,
                              as_a=story_draft.as_a, i_want=story_draft.i_want, so_that=story_draft.so_that,
                              priority=story_draft.priority, source_agent_run_id=by_agent.get("product_owner"))
            next_story += 1
            feature.stories.append(story)
            stories[story_draft.ref] = story
            ref_map[story_draft.ref] = story.key
            for i, text in enumerate(story_draft.acceptance_criteria):
                story.criteria.append(AcceptanceCriterion(project_id=pid, kind="functional", text=text,
                                                          source_agent="product_owner", position=i,
                                                          source_agent_run_id=by_agent.get("product_owner")))
    db.flush()
    for feature in db.scalars(select(Feature).where(Feature.workflow_run_id == run.id)).all():
        items_for_mentions.append(("feature", feature.id, f"{feature.title} {feature.description}"))

    def add_criterion(ref: str, kind: str, text: str, agent: str) -> None:
        story = stories.get(ref)
        if story is not None:
            story.criteria.append(AcceptanceCriterion(project_id=pid, kind=kind, text=text, source_agent=agent,
                                                      position=len(story.criteria),
                                                      source_agent_run_id=by_agent.get(agent)))

    for rule in ba.business_rules:
        for ref in rule.story_refs:
            add_criterion(ref, "business", rule.rule, "business_analyst")
    for edge in ba.edge_cases:
        add_criterion(edge.story_ref, "edge", f"{edge.scenario} → {edge.expected_behavior}", "business_analyst")
    for extra in ba.additional_acceptance_criteria:
        add_criterion(extra.story_ref, "functional", extra.criterion, "business_analyst")

    for spec in ux.story_specs:
        story = stories.get(spec.story_ref)
        if story is None or story.ux_spec is not None:
            continue
        story.ux_spec = UxSpec(project_id=pid, user_flow=spec.user_flow,
                               screens=[s.model_dump() for s in spec.screens],
                               states=[s.model_dump() for s in spec.states], accessibility=spec.accessibility,
                               microcopy=[m.model_dump() for m in spec.microcopy], usability_risks=spec.usability_risks,
                               source_agent_run_id=by_agent.get("ux_designer"))
        for text in spec.ux_acceptance_criteria:
            add_criterion(spec.story_ref, "ux", text, "ux_designer")

    for scenario in qa.test_scenarios:
        story = stories.get(scenario.story_ref)
        if story is not None:
            story.test_scenarios.append(TestScenario(project_id=pid, position=len(story.test_scenarios),
                                                     title=scenario.title, type=scenario.type, steps=scenario.steps,
                                                     expected_result=scenario.expected_result,
                                                     source_agent_run_id=by_agent.get("qa_tester")))

    from app.services import code_parts
    project = db.get(Project, pid)
    tasks: dict[str, Task] = {}
    for draft in sm.tasks:
        story = stories.get(draft.story_ref)
        if story is None:
            continue
        task = Task(project_id=pid, key=f"T-{next_task}", position=len(story.tasks), title=draft.title,
                    type=draft.type, description=draft.description, acceptance_criteria=draft.acceptance_criteria,
                    estimate_points=draft.estimate_points, source_agent_run_id=by_agent.get("scrum_master"),
                    needs_graphics=draft.needs_graphics,
                    part=code_parts.guess_part(project, draft.title, draft.description, draft.type))
        next_task += 1
        story.tasks.append(task)
        tasks[draft.ref] = task
        ref_map[draft.ref] = task.key
    db.flush()
    for draft in sm.tasks:
        for dep in draft.depends_on:
            if draft.ref in tasks and dep in tasks:
                db.add(TaskDependency(task_id=tasks[draft.ref].id, depends_on_id=tasks[dep].id))
    for story in stories.values():
        items_for_mentions.append(("story", story.id, f"{story.title} {story.as_a} {story.i_want} {story.so_that}"))
    for task in tasks.values():
        items_for_mentions.append(("task", task.id, f"{task.title} {task.description}"))
    # Existing requirements too, so a concept introduced now connects to earlier requirements that use it.
    for other in db.scalars(select(Requirement).where(Requirement.project_id == pid,
                                                      Requirement.id != requirement.id)).all():
        items_for_mentions.append(("requirement", other.id, f"{other.title} {other.description}"))

    # Concepts: the ones the agents named are linked to the requirement; then every glossary
    # concept is linked to whichever new items mention it.
    named = knowledge.upsert_concepts(db, pid, [*po.concepts, *ba.concepts])
    for concept in named:
        knowledge.add_link(db, project_id=pid, source_type="concept", source_id=concept.id,
                           target_type="requirement", target_id=requirement.id, relation="mentions",
                           rationale="Identified by the analysis agents", created_by=created_by)
    knowledge.link_mentions(db, pid, items_for_mentions, created_by)

    keys = {r.key: r for r in db.scalars(select(Requirement).where(Requirement.project_id == pid)).all()}
    for relation in ba.related_requirements:
        other = keys.get(relation.requirement_key)
        if other is not None and other.id != requirement.id:
            knowledge.add_link(db, project_id=pid, source_type="requirement", source_id=requirement.id,
                               target_type="requirement", target_id=other.id, relation=relation.relation,
                               rationale=relation.rationale, created_by=created_by)
    run.state_snapshot = {**run.state_snapshot, "ref_map": ref_map}
    db.flush()


# --- human decision ----------------------------------------------------------

def _discard_drafts(db: Session, run: WorkflowRun) -> None:
    db.execute(delete(TraceLink).where(TraceLink.created_by == f"run:{run.id}"))
    for feature in db.scalars(select(Feature).where(Feature.workflow_run_id == run.id)).all():
        db.delete(feature)


def _approved_backlog_lines(db: Session, run_id: uuid.UUID, tasks: bool) -> list[str]:
    lines = []
    for feature in db.scalars(select(Feature).where(Feature.workflow_run_id == run_id, Feature.status != "superseded")
                              .order_by(Feature.key)).all():
        lines.append(f"- Epic {feature.key}: {feature.title}")
        for story in [s for s in feature.stories if s.status != "superseded"]:
            lines.append(f"  - Story {story.key}: {story.title}")
            if tasks:
                lines += [f"    - Task {t.key} ({t.type}, {t.status}): {t.title}" for t in story.tasks if t.status != "cancelled"]
    return lines


def _norm(text: str | None) -> str:
    return re.sub(r"\W+", " ", (text or "").lower()).strip()


def _similarity(a: str, b: str) -> float:
    wa, wb = set(_norm(a).split()), set(_norm(b).split())
    return len(wa & wb) / len(wa | wb) if wa and wb else 0.0


def _pair(old: list, new: list, same=lambda o, n: True) -> tuple[list[tuple], list]:
    """Match each new item to an old one: the same title; then the most similar title (half of the words shared);
    then, when exactly one old and one new item are left (a rename), those two. Tasks only match tasks of the same
    type (`same`). Anything else is new or no longer there, for the owner to decide. Returns
    ([(old or None, new)], old items left unmatched)."""
    free, match = list(old), {}
    for n in new:
        hit = next((o for o in free if _norm(o.title) == _norm(n.title) and same(o, n)), None)
        if hit is not None:
            match[id(n)] = hit
            free.remove(hit)
    scored = sorted(((_similarity(o.title, n.title), i, j) for j, n in enumerate(new) if id(n) not in match
                     for i, o in enumerate(old) if o in free and same(o, n)), reverse=True)
    for score, i, j in scored:
        if score < 0.5:
            break
        if id(new[j]) not in match and old[i] in free:
            match[id(new[j])] = old[i]
            free.remove(old[i])
    left = [n for n in new if id(n) not in match]
    if len(left) == 1 and len(free) == 1 and same(free[0], left[0]):
        match[id(left[0])] = free.pop()
    return [(match.get(id(n)), n) for n in new], free


def _retire_task(db: Session, task: Task, run: WorkflowRun, actor: str, report: dict) -> None:
    if task.status in ("backlog", "draft") and task.sprint_id is None:
        db.add(TaskEvent(project_id=task.project_id, task_id=task.id, from_status=task.status, to_status="cancelled",
                         actor=actor, note=f"No longer in the revised analysis ({run.id})"))
        task.status = "cancelled"
        report["cancelled_tasks"].append(task.key)
    elif task.status != "cancelled":
        report["kept_started_tasks"].append(task.key)


# --- overriding the approved backlog with an approved revision -------------------------------------------------
# The plan pairs the revision's epics, stories and tasks with the approved ones (same title, otherwise the same order;
# tasks of the same type) and says, for each, what approving does. The owner can change each choice:
#   matched      update (the revision's content replaces it; key, designs, links, sprint stay) | keep (unchanged)
#   no longer in the revision   retire (superseded; tasks not started are cancelled) | keep
#   new          add | skip (not added)
# Items with progress (started, in a sprint, with chosen designs or development) default to keep.

def _task_progress(db: Session, task: Task) -> dict:
    from app.models.design import DesignAsset
    designs = db.scalars(select(DesignAsset.name).where(DesignAsset.task_id == task.id,
                                                        DesignAsset.status == "selected")).all()
    sprint = db.get(Sprint, task.sprint_id) if task.sprint_id else None
    dev = (task.outputs or {}).get("development")
    started = task.status not in ("draft", "backlog", "cancelled") or task.sprint_id is not None
    return {"status": task.status, "sprint": sprint.key if sprint else None, "designs": list(designs),
            "linked_inputs": len(task.inputs or []), "developed": bool(dev),
            "commit": (dev or {}).get("commit"), "has_work": bool(started or designs or dev)}


def _progress(db: Session, row) -> dict:
    if isinstance(row, Task):
        return _task_progress(db, row)
    tasks = [t for s in (row.stories if isinstance(row, Feature) else [row]) for t in s.tasks if t.status != "cancelled"]
    working = [t.key for t in tasks if _task_progress(db, t)["has_work"]]
    return {"status": row.status, "tasks": len(tasks), "tasks_with_work": working, "has_work": bool(working)}


def _plan(db: Session, old_run_id: uuid.UUID, new_run: WorkflowRun) -> list[dict]:
    """The entries of the override (rows included under "_old"/"_new"), in backlog order."""
    entries: list[dict] = []

    def entry(kind, old, new, parent, children=None):
        if old is not None and new is not None:
            situation, options = "matched", ["update", "keep"]
        elif old is not None:
            situation, options = "removed", ["retire", "keep"]
        else:
            situation, options = "new", ["add", "skip"]
        progress = _progress(db, old) if old is not None else None
        default = {"matched": "keep" if progress["has_work"] else "update",
                   "removed": "keep" if progress["has_work"] else "retire", "new": "add"}[situation] if progress else "add"
        e = {"id": f"old:{old.key}" if old is not None else f"new:{new.key}", "kind": kind, "situation": situation,
             "options": options, "default": default, "parent": parent,
             "old": {"key": old.key, "title": old.title, "progress": progress} if old is not None else None,
             "new": {"key": new.key, "title": new.title, "contains": children or []} if new is not None else None,
             "_old": old, "_new": new}
        entries.append(e)
        return e["id"]

    old_features = db.scalars(select(Feature).where(Feature.workflow_run_id == old_run_id,
                                                    Feature.status != "superseded").order_by(Feature.key)).all()
    new_features = db.scalars(select(Feature).where(Feature.workflow_run_id == new_run.id).order_by(Feature.key)).all()
    pairs, gone = _pair(old_features, new_features)
    for of, nf in pairs:
        if of is None:
            entry("epic", None, nf, None, [s.key for s in nf.stories] + [t.key for s in nf.stories for t in s.tasks])
            continue
        fid = entry("epic", of, nf, None)
        story_pairs, old_left = _pair([s for s in of.stories if s.status != "superseded"], list(nf.stories))
        for os_, ns in story_pairs:
            if os_ is None:
                entry("story", None, ns, fid, [t.key for t in ns.tasks])
                continue
            sid = entry("story", os_, ns, fid)
            task_pairs, tasks_left = _pair([t for t in os_.tasks if t.status != "cancelled"], list(ns.tasks),
                                           same=lambda o, n: o.type == n.type)
            for ot, nt in task_pairs:
                entry("task", ot, nt, sid)
            for ot in tasks_left:
                entry("task", ot, None, sid)
        for os_ in old_left:
            sid = entry("story", os_, None, fid)
            for ot in [t for t in os_.tasks if t.status != "cancelled"]:
                entry("task", ot, None, sid)
    for of in gone:
        fid = entry("epic", of, None, None)
        for os_ in [s for s in of.stories if s.status != "superseded"]:
            sid = entry("story", os_, None, fid)
            for ot in [t for t in os_.tasks if t.status != "cancelled"]:
                entry("task", ot, None, sid)
    return entries


def override_plan(db: Session, run: WorkflowRun) -> list[dict]:
    """What approving this revision does to the approved backlog, item by item (for the owner to choose)."""
    revises = run.state_snapshot.get("revises_run_id")
    if not revises or run.status != "awaiting_approval":
        return []
    return [{k: v for k, v in e.items() if not k.startswith("_")} for e in _plan(db, uuid.UUID(revises), run)]


def _replace_backlog(db: Session, old_run_id: uuid.UUID, new_run: WorkflowRun, actor: str,
                     choices: dict[str, str] | None = None) -> dict:
    """Apply the override plan with the owner's choices (the defaults where none is given)."""
    old = db.get(WorkflowRun, old_run_id)
    plan = _plan(db, old_run_id, new_run)
    choices = choices or {}
    action = {e["id"]: (choices.get(e["id"]) if choices.get(e["id"]) in e["options"] else e["default"]) for e in plan}
    # an item kept while it is no longer in the revision keeps its epic/story too
    by_id = {e["id"]: e for e in plan}
    for e in plan:
        if e["situation"] == "removed" and action[e["id"]] == "keep":
            parent = e["parent"]
            while parent:
                if by_id[parent]["situation"] == "removed":
                    action[parent] = "keep"
                parent = by_id[parent]["parent"]
    report = {"run_id": str(old_run_id), "updated": [], "kept": [], "added": [], "not_added": [], "superseded": [],
              "cancelled_tasks": [], "kept_started_tasks": [], "choices": action}
    id_map: dict[uuid.UUID, uuid.UUID] = {}
    key_map: dict[str, str] = {}
    drop: list = []
    skipped_new: set[uuid.UUID] = set()
    kept_unchanged: set[uuid.UUID] = set()
    new_task_ids = [t.id for f in db.scalars(select(Feature).where(Feature.workflow_run_id == new_run.id)).all()
                    for s in f.stories for t in s.tasks]
    new_deps = db.scalars(select(TaskDependency).where(TaskDependency.task_id.in_(new_task_ids))).all() if new_task_ids else []
    dep_pairs = [(d.task_id, d.depends_on_id) for d in new_deps]
    for d in new_deps:
        db.delete(d)
    db.flush()
    parent_row = {}  # plan id -> the row that stays (for new children)
    fields = {"epic": ("title", "description", "business_value", "priority", "source_agent_run_id"),
              "story": ("title", "as_a", "i_want", "so_that", "priority", "position", "source_agent_run_id"),
              "task": ("title", "type", "description", "acceptance_criteria", "estimate_points", "position",
                       "needs_graphics", "source_agent_run_id")}
    ux_fields = ("user_flow", "screens", "states", "accessibility", "microcopy", "usability_risks")
    for e in plan:
        old_row, new_row, choice = e["_old"], e["_new"], action[e["id"]]
        if e["situation"] == "matched":
            id_map[new_row.id], key_map[new_row.key] = old_row.id, old_row.key
            drop.append(new_row)
            parent_row[e["id"]] = old_row
            if e["kind"] == "epic":
                old_row.workflow_run_id, old_row.status = new_run.id, "approved"
            elif e["kind"] == "story":
                old_row.status = "approved"
            if choice == "keep":
                report["kept"].append(old_row.key)
                if e["kind"] == "task":
                    kept_unchanged.add(old_row.id)
                continue
            report["updated"].append(old_row.key)
            for field in fields[e["kind"]]:
                setattr(old_row, field, getattr(new_row, field))
            if e["kind"] == "story":
                old_row.criteria.clear()
                for c in new_row.criteria:
                    old_row.criteria.append(AcceptanceCriterion(project_id=c.project_id, kind=c.kind, text=c.text,
                                                                source_agent=c.source_agent, position=c.position,
                                                                source_agent_run_id=c.source_agent_run_id))
                old_row.test_scenarios.clear()
                for t in new_row.test_scenarios:
                    old_row.test_scenarios.append(TestScenario(project_id=t.project_id, position=t.position, title=t.title,
                                                               type=t.type, steps=t.steps, expected_result=t.expected_result,
                                                               source_agent_run_id=t.source_agent_run_id))
                if new_row.ux_spec is not None:
                    if old_row.ux_spec is None:
                        old_row.ux_spec = UxSpec(project_id=new_row.project_id,
                                                 source_agent_run_id=new_row.ux_spec.source_agent_run_id,
                                                 **{f: getattr(new_row.ux_spec, f) for f in ux_fields})
                    else:
                        spec = old_row.ux_spec
                        spec.history = [*(spec.history or []), {f: getattr(spec, f) for f in ux_fields}]
                        for f in ux_fields:
                            setattr(spec, f, getattr(new_row.ux_spec, f))
                        spec.status, spec.source_agent_run_id = "current", new_row.ux_spec.source_agent_run_id
            if e["kind"] == "task":
                started = not (old_row.status in ("draft", "backlog", "cancelled") and old_row.sprint_id is None)
                before = old_row.status
                if not started:
                    old_row.status = "backlog"
                db.add(TaskEvent(project_id=old_row.project_id, task_id=old_row.id, from_status=before,
                                 to_status=old_row.status, actor=actor,
                                 note=f"Updated by the revised analysis ({new_run.id})"
                                 + (" — it had already started; check its work against the new content" if started else "")))
        elif e["situation"] == "new":
            parent = parent_row.get(e["parent"]) if e["parent"] else None
            if choice == "skip":
                report["not_added"].append(new_row.key)
                skipped_new.update([new_row.id] + [t.id for t in getattr(new_row, "tasks", [])]
                                   + [t.id for s in getattr(new_row, "stories", []) for t in s.tasks])
                drop.append(new_row)
                continue
            report["added"] += [new_row.key, *e["new"]["contains"]]
            if parent is not None:
                (parent.stories if e["kind"] == "story" else parent.tasks).append(new_row)
        else:  # no longer in the revision
            if choice == "keep":
                report["kept"].append(old_row.key)
                if e["kind"] == "epic":
                    old_row.workflow_run_id = new_run.id
                continue
            report["superseded"].append(old_row.key)
            if e["kind"] == "task":
                _retire_task(db, old_row, new_run, actor, report)
            else:
                old_row.status = "superseded"
    db.flush()
    kept_tasks = [v for k, v in id_map.items() if k in set(new_task_ids) and v not in kept_unchanged]
    if kept_tasks:
        db.execute(delete(TaskDependency).where(TaskDependency.task_id.in_(kept_tasks)))
    seen = set()
    for task_id, dep_id in dep_pairs:
        if task_id in skipped_new or dep_id in skipped_new:
            continue
        pair = (id_map.get(task_id, task_id), id_map.get(dep_id, dep_id))
        if pair[0] in kept_unchanged or pair in seen or pair[0] == pair[1]:
            continue
        seen.add(pair)
        db.add(TaskDependency(task_id=pair[0], depends_on_id=pair[1]))
    db.execute(delete(TraceLink).where(TraceLink.created_by == f"run:{old_run_id}"))
    for link in db.scalars(select(TraceLink).where(TraceLink.created_by == f"run:{new_run.id}")).all():
        if link.source_id in skipped_new or link.target_id in skipped_new:
            db.delete(link)
            continue
        link.source_id = id_map.get(link.source_id, link.source_id)
        link.target_id = id_map.get(link.target_id, link.target_id)
    for row in reversed(drop):  # tasks, then stories, then epics
        db.delete(row)
    db.flush()
    new_run.state_snapshot = {**new_run.state_snapshot,
                              "ref_map": {ref: key_map.get(k, k) for ref, k in (new_run.state_snapshot.get("ref_map") or {}).items()},
                              "replaced_keys": key_map}
    if old is not None and old.status == "approved":
        old.status, old.current_step = "superseded", "done"
    return report


def decide(db: Session, approval: Approval, decision: str, comment: str | None, actor: str,
           override_choices: dict[str, str] | None = None) -> WorkflowRun | None:
    if approval.status != "pending":
        raise HTTPException(status_code=409, detail="This approval has already been decided")
    run = db.get(WorkflowRun, approval.workflow_run_id)
    requirement = db.get(Requirement, uuid.UUID(run.state_snapshot["requirement_id"]))
    if decision == "request_changes" and not (comment or "").strip():
        raise HTTPException(status_code=422, detail="Describe the changes you want in 'comment'")
    if decision != "approve" and (comment or "").strip():
        from app.services.skills import feedback_from_decision
        feedback_from_decision(db, run, decision, comment)
    approval.status = {"approve": "approved", "reject": "rejected", "request_changes": "changes_requested"}[decision]
    approval.decision = comment
    approval.decided_by = actor
    approval.decided_at = datetime.now(timezone.utc)
    questions.promote(run, actor)  # saved answers are kept whatever the decision
    new_run = None
    if decision == "approve":
        features = db.scalars(select(Feature).where(Feature.workflow_run_id == run.id)).all()
        for feature in features:
            feature.status = "approved"
            for story in feature.stories:
                story.status = "approved"
                for task in story.tasks:
                    task.status = "backlog"
        requirement.analysis_status = "approved"
        requirement.status = "approved"
        run.status = "approved"
        from app.services import sub_projects  # new sub-projects the architect proposed: the owner decides
        sub_projects.record_proposals(db, requirement, (run.state_snapshot.get("outputs") or {}).get("solution_architect"))
        if run.state_snapshot.get("revises_run_id"):
            replaced = _replace_backlog(db, uuid.UUID(run.state_snapshot["revises_run_id"]), run, actor, override_choices)
            run.state_snapshot = {**run.state_snapshot, "replaced": replaced}
    else:
        _discard_drafts(db, run)
        run.status = "rejected" if decision == "reject" else "changes_requested"
        requirement.analysis_status = "rejected" if decision == "reject" else "analyzing"
        if decision == "reject" and run.state_snapshot.get("revises_run_id"):
            requirement.analysis_status = "approved"  # the revision is dropped; the approved analysis stays
    run.current_step = "done"
    record_audit(db, actor=actor, action=f"analysis.{approval.status}", entity_type="requirement",
                 entity_id=requirement.id, project_id=run.project_id,
                 after={"workflow_run_id": str(run.id), "comment": comment})
    db.commit()
    if decision == "request_changes":
        new_run = start_analysis(db, requirement, actor, feedback=comment, previous_run=run)
    project_files.sync_quietly(run.project_id)
    return new_run
