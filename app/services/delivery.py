"""Delivery planning: requirements -> phases -> sprints.

    generate -> Requirements Learner (history of every analysed requirement + delivery results so far)
             -> Delivery Planner (ordered phases) -> proposed -> approve: the plan becomes current, its first open
                                                                 phase active
                                                   -> request changes: planned again with your comment
                                                   -> reject
    Sprint planning takes its tasks from the active phase. A phase is done when every task of its requirements is
    done (or when you complete it); the next phase becomes active. Re-planning keeps the finished phases, and the
    Learner reads their results, so each next phase is planned with what was learned.
"""
import json
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.plan_specs import (DELIVERY_PLANNER, PLAN_PIPELINE, REQUIREMENTS_LEARNER, check_delivery_plan,
                                   check_learner)
from app.agents.runner import AgentFailed, run_agent
from app.db.session import SessionLocal
from app.llm.catalog import ModelSelection
from app.models.backlog import Bug, Feature, Sprint, Task, TaskDependency, UserStory
from app.models.delivery import DeliveryPhase, DeliveryPlan
from app.models.project import Project, Requirement
from app.models.workflow import Approval, WorkflowRun
from app.services import console, project_files, stopping
from app.services.audit import record_audit

logger = logging.getLogger(__name__)
WORKFLOW_TYPE = "delivery_planning"
ACTIVE = ("queued", "running")
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="delivery")
RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
STORY_RANK = {"must": 0, "should": 1, "could": 2, "wont": 3}
DEFAULT_CAPACITY = 20  # points per suggested sprint when there is no velocity yet


def _key_number(key: str) -> int:
    try:
        return int(key.split("-")[1])
    except (IndexError, ValueError):
        return 10**6


# --- reading the project ------------------------------------------------------------------------------------

def current_plan(db: Session, project_id: uuid.UUID) -> DeliveryPlan | None:
    return db.scalar(select(DeliveryPlan).where(DeliveryPlan.project_id == project_id, DeliveryPlan.status == "approved")
                     .order_by(DeliveryPlan.version.desc()))


def phases_of(db: Session, plan: DeliveryPlan | None) -> list[DeliveryPhase]:
    if plan is None:
        return []
    return list(db.scalars(select(DeliveryPhase).where(DeliveryPhase.plan_id == plan.id)
                           .order_by(DeliveryPhase.position)).all())


def tasks_by_requirement(db: Session, project_id: uuid.UUID) -> dict[uuid.UUID, list[Task]]:
    rows = db.execute(select(Feature.requirement_id, Task).join(UserStory, UserStory.feature_id == Feature.id)
                      .join(Task, Task.story_id == UserStory.id)
                      .where(Feature.project_id == project_id, Feature.status == "approved")).all()
    result: dict[uuid.UUID, list[Task]] = {}
    for requirement_id, task in rows:
        result.setdefault(requirement_id, []).append(task)
    return result


# --- the backlog: epics (features) -> stories -> tasks ----------------------------------------------------------

def _open(task: Task) -> bool:
    """Not started yet and outside any sprint: a task the planner can put in a sprint."""
    return task.status == "backlog" and task.sprint_id is None


def _live(task: Task) -> bool:
    return task.status != "cancelled"


def approved_epics(db: Session, project_id: uuid.UUID) -> list[Feature]:
    return sorted(db.scalars(select(Feature).where(Feature.project_id == project_id, Feature.status == "approved")).all(),
                  key=lambda f: _key_number(f.key))


def phase_feature_ids(db: Session, phase: DeliveryPhase) -> set[uuid.UUID]:
    """The epics of a phase (plans made before epics existed list requirements: their epics)."""
    if phase.epic_keys:
        return set(db.scalars(select(Feature.id).where(Feature.project_id == phase.project_id,
                                                         Feature.key.in_(phase.epic_keys))).all())
    req_ids = db.scalars(select(Requirement.id).where(Requirement.project_id == phase.project_id,
                                                      Requirement.key.in_(phase.requirement_keys or []))).all()
    return set(db.scalars(select(Feature.id).where(Feature.requirement_id.in_(req_ids), Feature.status == "approved")).all())


def _epics_to_plan(db: Session, project: Project) -> list[Feature]:
    """Approved epics with work left (a live task not done), outside the finished phases."""
    done_ids = {fid for phase in phases_of(db, current_plan(db, project.id)) if phase.status == "done"
                for fid in phase_feature_ids(db, phase)}
    result = []
    for feature in approved_epics(db, project.id):
        live = [t for s in feature.stories for t in s.tasks if _live(t)]
        if feature.id not in done_ids and live and not all(t.status == "done" for t in live):
            result.append(feature)
    return result


def epic_info(db: Session, features: list[Feature]) -> dict[str, dict]:
    """F-n -> what the planner reads and the checks use: requirement, priorities, stories and tasks."""
    if not features:
        return {}
    task_ids = [t.id for f in features for s in f.stories for t in s.tasks]
    keys = dict(db.execute(select(Task.id, Task.key).where(Task.project_id == features[0].project_id)).all())
    deps: dict[uuid.UUID, list[str]] = {}
    for dep in db.scalars(select(TaskDependency).where(TaskDependency.task_id.in_(task_ids))).all():
        deps.setdefault(dep.task_id, []).append(keys[dep.depends_on_id])
    sprints = dict(db.execute(select(Sprint.id, Sprint.key).where(Sprint.project_id == features[0].project_id)).all())
    info = {}
    for f in features:
        requirement = db.get(Requirement, f.requirement_id)
        tasks = {t.key: {"title": t.title, "type": t.type, "points": t.estimate_points, "status": t.status,
                         "sprint": sprints.get(t.sprint_id), "story": s.key, "story_priority": s.priority,
                         "depends_on": sorted(deps.get(t.id, [])), "open": _open(t)}
                 for s in f.stories for t in s.tasks if _live(t)}
        info[f.key] = {"title": f.title, "priority": f.priority, "business_value": f.business_value,
                       "requirement": requirement.key, "requirement_title": requirement.title,
                       "requirement_priority": requirement.priority,
                       "stories": [{"key": s.key, "title": s.title, "priority": s.priority} for s in f.stories],
                       "tasks": tasks, "points": sum(t["points"] for t in tasks.values()),
                       "open_points": sum(t["points"] for t in tasks.values() if t["open"])}
    return info


def sprint_capacity(db: Session, project_id: uuid.UUID) -> int:
    from app.services.sprints import velocity
    return velocity(db, project_id) or DEFAULT_CAPACITY


def requirement_cards(db: Session, project: Project) -> list[dict]:
    """Every requirement as a card: priority, analysis state, size and progress, and its phase."""
    tasks = tasks_by_requirement(db, project.id)
    phase_of = {key: phase.key for phase in phases_of(db, current_plan(db, project.id)) for key in phase.requirement_keys}
    cards = []
    for r in sorted(db.scalars(select(Requirement).where(Requirement.project_id == project.id)).all(),
                    key=lambda r: _key_number(r.key)):
        own = tasks.get(r.id, [])
        cards.append({"key": r.key, "title": r.title, "priority": r.priority, "analysis_status": r.analysis_status,
                      "plannable": r.analysis_status == "approved", "points": sum(t.estimate_points for t in own),
                      "tasks": len(own), "tasks_done": sum(t.status == "done" for t in own),
                      "phase": phase_of.get(r.key)})
    return cards


def _history(db: Session, requirement: Requirement, tasks: list[Task]) -> dict:
    """What the analysis rounds of one requirement produced and what the owner decided."""
    runs = db.scalars(select(WorkflowRun).where(
        WorkflowRun.project_id == requirement.project_id, WorkflowRun.workflow_type == "requirement_analysis",
        WorkflowRun.state_snapshot["requirement_id"].as_string() == str(requirement.id))
        .order_by(WorkflowRun.created_at)).all()
    rounds = []
    for run in runs:
        approval = db.scalar(select(Approval).where(Approval.workflow_run_id == run.id))
        rounds.append({"status": run.status, "owner_feedback": run.state_snapshot.get("feedback"),
                       "decision_comment": approval.decision if approval else None,
                       "answers": [{"question": a["question"], "answer": a["answer"]}
                                   for a in run.state_snapshot.get("answers") or []]})
    approved = next((r for r in reversed(runs) if r.status == "approved"), None)
    out = approved.state_snapshot.get("outputs", {}) if approved else {}
    po, ba = out.get("product_owner") or {}, out.get("business_analyst") or {}

    def question(q):
        return q if isinstance(q, str) else (q or {}).get("question", "")

    return {"key": requirement.key, "title": requirement.title, "priority": requirement.priority,
            "description": requirement.description[:1500], "summary": po.get("summary"),
            "goals": po.get("goals", []), "open_questions": [question(q) for q in po.get("open_questions", [])],
            "gaps": [g.get("question_for_owner") for g in ba.get("gaps", [])],
            "related_requirements": ba.get("related_requirements", []),
            "features": [f.get("title") for f in po.get("features", [])],
            "tasks": len(tasks), "points": sum(t.estimate_points for t in tasks),
            "tasks_done": sum(t.status == "done" for t in tasks), "analysis_rounds": rounds}


def _delivered(db: Session, project: Project, tasks: dict) -> list[dict]:
    """Finished phases and their results, and the sprints so far: what the Learner learns from."""
    by_key = {r.key: r for r in db.scalars(select(Requirement).where(Requirement.project_id == project.id))}
    result = []
    for phase in [p for p in phases_of(db, current_plan(db, project.id)) if p.status == "done"]:
        own = [t for key in phase.requirement_keys if key in by_key for t in tasks.get(by_key[key].id, [])]
        bugs = db.scalar(select(func.count()).select_from(Bug).where(Bug.task_id.in_([t.id for t in own]))) if own else 0
        result.append({"phase": phase.key, "name": phase.name, "goal": phase.goal, "requirements": phase.requirement_keys,
                       "tasks_done": sum(t.status == "done" for t in own), "tasks": len(own), "bugs": bugs})
    sprints = db.scalars(select(Sprint).where(Sprint.project_id == project.id, Sprint.status == "completed")
                         .order_by(Sprint.created_at)).all()
    for sprint in sprints:
        done = db.scalar(select(func.coalesce(func.sum(Task.estimate_points), 0))
                         .where(Task.sprint_id == sprint.id, Task.status == "done")) or 0
        result.append({"sprint": sprint.key, "goal": sprint.goal, "capacity": sprint.capacity_points,
                       "points_done": done})
    return result


def _to_plan(db: Session, project: Project) -> list[Requirement]:
    """The requirements of the epics to plan (their analysis history is what the Learner reads)."""
    ids = {f.requirement_id for f in _epics_to_plan(db, project)}
    requirements = [db.get(Requirement, i) for i in ids]
    return sorted(requirements, key=lambda r: (RANK.get(r.priority, 9), _key_number(r.key)))


def build_context(db: Session, project: Project, state: dict, agent_key: str) -> str:
    from app.agents import context
    from app.i18n import language_line
    tasks = tasks_by_requirement(db, project.id)
    to_plan = _to_plan(db, project)
    from app.services import stacks
    from app.services import project_knowledge as knowledge
    lines = [f"# Project: {project.name}", project.description or "", "", stacks.project_context(project),
             knowledge.context(db, project.id, "planner"), "",
             "# Requirements to plan (analysed and approved; with their analysis history)", "```json",
             context.fit([_history(db, r, tasks.get(r.id, [])) for r in to_plan], context.budget() // 3)[0], "```"]
    others = [c for c in requirement_cards(db, project) if c["key"] not in {r.key for r in to_plan}]
    if others:
        lines += ["", "# Other requirements (not analysed yet, or already delivered)"]
        lines += [f"- {c['key']} ({c['priority']}, {c['analysis_status'].replace('_', ' ')}"
                  f"{', delivered in ' + c['phase'] if c['phase'] else ''}): {c['title']}" for c in others]
    epics = epic_info(db, _epics_to_plan(db, project))
    capacity = state.get("capacity") or sprint_capacity(db, project.id)
    lines += ["", "# Backlog to plan (ready epics -> stories -> tasks; open = not started and outside any sprint)",
              f"Sprint capacity: {capacity} points per sprint", "```json",
              context.fit(epics, context.budget() // 3)[0], "```"]
    delivered = _delivered(db, project, tasks)
    lines += ["", "# Delivered so far (finished phases and sprints)"]
    lines += [f"- {json.dumps(d, ensure_ascii=False)}" for d in delivered] or ["(nothing delivered yet: this is the first plan)"]
    if state.get("feedback"):
        lines += ["", "# Feedback from the project owner on the previous plan (address all of it)", state["feedback"]]
    if agent_key == "delivery_planner":
        lines += ["", "# Output of the Requirements Learner", "```json",
                  context.fit(state["outputs"]["requirements_learner"], context.budget() // 4)[0], "```"]
    return language_line(project.language) + "\n".join(lines) + "\n\nProduce your output now."


# --- generating a plan ------------------------------------------------------------------------------------

def latest_run(db: Session, project_id: uuid.UUID) -> WorkflowRun | None:
    return db.scalar(select(WorkflowRun).where(WorkflowRun.project_id == project_id,
                                               WorkflowRun.workflow_type == WORKFLOW_TYPE)
                     .order_by(WorkflowRun.created_at.desc()))


def generate(db: Session, project: Project, actor: str, models: ModelSelection | None = None,
             feedback: str | None = None, previous: WorkflowRun | None = None, capacity: int | None = None) -> WorkflowRun:
    current = latest_run(db, project.id)
    if current is not None and current.status in ACTIVE:
        raise HTTPException(status_code=409, detail="A delivery plan is being prepared")
    if not _epics_to_plan(db, project):
        raise HTTPException(status_code=409, detail="The backlog has no ready epics to plan: approve a requirement analysis first")
    if capacity is None and previous is not None:
        capacity = previous.state_snapshot.get("capacity")
    if capacity is None and current_plan(db, project.id) is not None:  # keep the capacity of the plan in force
        capacity = current_plan(db, project.id).sprint_capacity
    capacity = capacity or sprint_capacity(db, project.id)
    if current is not None and current.status == "awaiting_approval" and current is not previous:
        _supersede(db, current, actor)
    if models is None and (previous or current) is not None:
        models = ModelSelection.model_validate((previous or current).state_snapshot.get("models") or {})
    version = (db.scalar(select(func.max(DeliveryPlan.version)).where(DeliveryPlan.project_id == project.id)) or 0) + 1
    run = WorkflowRun(project_id=project.id, workflow_type=WORKFLOW_TYPE, status="queued", current_step="queued",
                      state_snapshot={"project_id": str(project.id), "actor": actor, "feedback": feedback,
                                      "outputs": {}, "warnings": {}, "version": version, "capacity": capacity,
                                      "models": (models or ModelSelection()).model_dump(mode="json")})
    db.add(run)
    db.flush()
    db.add(DeliveryPlan(project_id=project.id, workflow_run_id=run.id, version=version, status="planning",
                        created_by=actor, sprint_capacity=capacity))
    record_audit(db, actor=actor, action="delivery_plan.started", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"workflow_run_id": str(run.id), "version": version, "feedback": feedback})
    db.commit()
    _executor.submit(run_pipeline, run.id)
    return run


def _plan_of(db: Session, run: WorkflowRun) -> DeliveryPlan:
    return db.scalar(select(DeliveryPlan).where(DeliveryPlan.workflow_run_id == run.id))


def _supersede(db: Session, run: WorkflowRun, actor: str) -> None:
    approval = db.scalar(select(Approval).where(Approval.workflow_run_id == run.id, Approval.status == "pending"))
    if approval is not None:
        approval.status, approval.decided_by = "superseded", actor
        approval.decided_at, approval.decision = datetime.now(timezone.utc), "Replaced by a newer plan"
    run.status, run.current_step = "superseded", "done"
    plan = _plan_of(db, run)
    if plan is not None:
        plan.status = "superseded"


def run_pipeline(run_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        run = db.get(WorkflowRun, run_id)
        project = db.get(Project, run.project_id)
        try:
            run.status = "running"
            db.commit()
            models = ModelSelection.model_validate(run.state_snapshot.get("models") or {})
            keys = [r.key for r in _to_plan(db, project)]
            epics = epic_info(db, _epics_to_plan(db, project))
            capacity = run.state_snapshot.get("capacity") or sprint_capacity(db, project.id)
            console.write(run.id, "info", f"Planning delivery of {len(epics)} epic(s) ({', '.join(epics)}) from "
                                          f"{len(keys)} requirement(s); sprint capacity {capacity} points")
            for spec in PLAN_PIPELINE:
                state = run.state_snapshot
                if spec.key in state["outputs"]:
                    continue
                stopping.check(run.id, spec.key)
                run.current_step = spec.key
                db.commit()
                if spec is REQUIREMENTS_LEARNER:
                    validate = lambda out: check_learner(out, keys)  # noqa: E731
                else:
                    depends = _dependencies(state["outputs"]["requirements_learner"], keys)
                    validate = lambda out: check_delivery_plan(out, epics, capacity, depends)  # noqa: E731
                from app.llm import reading  # on Claude Code: it reads the project's shared context itself
                read_path, read_note = reading.for_planning(db, project, spec.key, models.choice_for(spec.key))
                with reading.project_folder(read_path):
                    output, warnings = run_agent(db, spec, project_id=project.id, workflow_run_id=run.id,
                                                 user_message=build_context(db, project, state, spec.key) + read_note,
                                                 validate=validate, choice=models.choice_for(spec.key))
                stopping.check(run.id, spec.key)  # stopped while it ran: its answer is not used
                run.state_snapshot = {**state, "outputs": {**state["outputs"], spec.key: output.model_dump(mode="json")},
                                      "warnings": {**state["warnings"], spec.key: warnings}}
                db.commit()
            _save(db, run, project, epics, capacity)
            console.write(run.id, "ok", "The delivery plan is ready for your decision")
        except Exception as exc:  # noqa: BLE001 - every failure is recorded on the run
            db.rollback()
            if isinstance(exc, stopping.Stopped):
                message = "Stopped"
            elif isinstance(exc, AgentFailed):
                message = f"{exc.agent_key} failed: {exc.message}"
            else:
                logger.exception("Delivery planning %s failed", run_id)
                message = "Unexpected error in delivery planning; see server logs"
            run = db.get(WorkflowRun, run_id)
            message = stopping.stopped_message(db, run, exc, message) or message
            run.status = "failed"
            run.state_snapshot = {**run.state_snapshot, "error": message}
            plan = _plan_of(db, run)
            if plan is not None:
                plan.status = "failed"
            db.commit()
            console.write(run_id, "error", message)
        project_files.sync_quietly(run.project_id)


def resume(db: Session, run: WorkflowRun, actor: str, agent_key: str | None = None, choice=None) -> WorkflowRun:
    """Continue from the first agent without an output; `choice` switches that agent's model."""
    from app.services.inception import with_model
    if run.status != "failed":
        raise HTTPException(status_code=409, detail="Only a failed or stopped planning run can be resumed")
    run.status = "queued"
    run.state_snapshot = with_model(run.state_snapshot, agent_key, choice) | {"error": None, "stopped": None}
    plan = _plan_of(db, run)
    if plan is not None:
        plan.status = "planning"
    db.commit()
    _executor.submit(run_pipeline, run.id)
    return run


def _dependencies(learner: dict, keys: list[str]) -> dict[str, list[str]]:
    return {i["requirement_key"]: [d for d in i.get("depends_on", []) if d in keys and d != i["requirement_key"]]
            for i in learner.get("insights", [])}


def _next_phase_number(db: Session, project_id: uuid.UUID) -> int:
    keys = db.scalars(select(DeliveryPhase.key).where(DeliveryPhase.project_id == project_id)).all()
    return max((_key_number(k) for k in keys), default=0) + 1


def _pack(tasks: list[str], epics_tasks: dict[str, dict], capacity: int) -> list[list[str]]:
    """Tasks in dependency order (then story priority), packed into sprints of at most `capacity` points."""
    pending, ordered = list(tasks), []
    while pending:
        ready = [t for t in pending if not any(d in pending for d in epics_tasks[t]["depends_on"])] or pending[:1]
        ready.sort(key=lambda t: (STORY_RANK.get(epics_tasks[t]["story_priority"], 9), _key_number(t)))
        ordered.append(ready[0])
        pending.remove(ready[0])
    sprints, current, points = [], [], 0
    for t in ordered:
        p = epics_tasks[t]["points"]
        if current and points + p > capacity:
            sprints.append(current)
            current, points = [], 0
        current.append(t)
        points += p
    return sprints + ([current] if current else [])


def _save(db: Session, run: WorkflowRun, project: Project, epics: dict[str, dict], capacity: int) -> None:
    """Phases of epics from the planner, each with its suggested sprints, after the finished phases. Unknown or
    repeated keys are dropped, forgotten epics deferred, and open tasks the planner left out get extra sprints."""
    out = run.state_snapshot["outputs"]["delivery_planner"]
    plan = _plan_of(db, run)
    all_tasks = {t: info for e in epics.values() for t, info in e["tasks"].items()}
    position = 0
    for done in [p for p in phases_of(db, current_plan(db, project.id)) if p.status == "done"]:
        db.add(DeliveryPhase(plan_id=plan.id, project_id=project.id, key=done.key, position=position, name=done.name,
                             goal=done.goal, rationale=done.rationale, exit_criteria=done.exit_criteria,
                             requirement_keys=done.requirement_keys, epic_keys=done.epic_keys,
                             sprint_suggestions=done.sprint_suggestions, status="done", completed_at=done.completed_at))
        position += 1
    number = _next_phase_number(db, project.id)
    placed: set[str] = set()
    used: set[str] = set()
    for phase in out["phases"]:
        own = [k for k in dict.fromkeys(phase.get("epic_keys", [])) if k in epics and k not in placed]
        if not own:
            continue
        placed.update(own)
        open_tasks = [t for e in own for t, info in epics[e]["tasks"].items() if info["open"]]
        suggestions = []
        for sprint in phase.get("sprints", []):
            keys = [t for t in dict.fromkeys(sprint["task_keys"]) if t in open_tasks and t not in used]
            if keys:
                used.update(keys)
                suggestions.append({"name": sprint["name"][:200], "goal": sprint["goal"], "rationale": sprint["rationale"],
                                    "task_keys": keys, "points": sum(all_tasks[t]["points"] for t in keys)})
        left = [t for t in open_tasks if t not in used]
        for i, keys in enumerate(_pack(left, all_tasks, capacity), 1):
            used.update(keys)
            suggestions.append({"name": f"{'Remaining tasks' if suggestions else 'Sprint'} {i}", "goal": phase["goal"],
                                "rationale": "Open tasks the planner left out, in dependency order", "task_keys": keys,
                                "points": sum(all_tasks[t]["points"] for t in keys)})
        requirement_keys = list(dict.fromkeys(epics[e]["requirement"] for e in own))
        db.add(DeliveryPhase(plan_id=plan.id, project_id=project.id, key=f"PH-{number}", position=position,
                             name=phase["name"][:200], goal=phase["goal"], rationale=phase["rationale"],
                             exit_criteria=phase["exit_criteria"], requirement_keys=requirement_keys, epic_keys=own,
                             sprint_suggestions=suggestions, status="planned"))
        number += 1
        position += 1
    deferred = [{"epic_key": d["epic_key"], "requirement_key": epics[d["epic_key"]]["requirement"], "reason": d["reason"]}
                for d in out["deferred"] if d["epic_key"] in epics and d["epic_key"] not in placed]
    deferred += [{"epic_key": k, "requirement_key": epics[k]["requirement"], "reason": "Not placed by the planner"}
                 for k in epics if k not in placed and k not in {d["epic_key"] for d in deferred}]
    plan.summary, plan.risks, plan.deferred, plan.status = out["summary"], out["risks"], deferred, "proposed"
    plan.insights = run.state_snapshot["outputs"]["requirements_learner"]
    db.add(Approval(project_id=project.id, workflow_run_id=run.id, approval_type="DELIVERY_PLAN",
                    requested_by="delivery_planner", status="pending",
                    requested_data={"version": plan.version, "phases": position, "deferred": len(deferred),
                                    "capacity": capacity}))
    run.status, run.current_step = "awaiting_approval", "human_approval"
    record_audit(db, actor=run.state_snapshot.get("actor", "system"), action="delivery_plan.proposed",
                 entity_type="project", entity_id=project.id, project_id=project.id,
                 after={"version": plan.version, "phases": position, "deferred": len(deferred)})
    db.commit()


def recover_interrupted() -> int:
    with SessionLocal() as db:
        runs = db.scalars(select(WorkflowRun).where(WorkflowRun.workflow_type == WORKFLOW_TYPE,
                                                    WorkflowRun.status.in_(ACTIVE))).all()
        for run in runs:
            run.status = "failed"
            run.state_snapshot = {**run.state_snapshot, "error": "Interrupted by a server restart; resume it"}
        db.commit()
        return len(runs)


# --- deciding, and following the phases ----------------------------------------------------------------------

def decide(db: Session, approval: Approval, decision: str, comment: str | None, actor: str) -> WorkflowRun | None:
    if approval.status != "pending":
        raise HTTPException(status_code=409, detail="This approval has already been decided")
    if decision == "request_changes" and not (comment or "").strip():
        raise HTTPException(status_code=422, detail="Describe the changes you want in 'comment'")
    run = db.get(WorkflowRun, approval.workflow_run_id)
    project = db.get(Project, run.project_id)
    plan = _plan_of(db, run)
    if decision != "approve" and (comment or "").strip():
        from app.services.skills import feedback_from_decision
        feedback_from_decision(db, run, decision, comment)
    approval.status = {"approve": "approved", "reject": "rejected", "request_changes": "changes_requested"}[decision]
    approval.decision, approval.decided_by, approval.decided_at = comment, actor, datetime.now(timezone.utc)
    run.status, run.current_step = approval.status, "done"
    plan.decided_at = datetime.now(timezone.utc)
    if decision == "approve":
        for old in db.scalars(select(DeliveryPlan).where(DeliveryPlan.project_id == project.id,
                                                         DeliveryPlan.status == "approved")).all():
            old.status = "superseded"
        plan.status = "approved"
        db.flush()
        refresh_phases(db, project.id)
    else:
        plan.status = approval.status
    record_audit(db, actor=actor, action=f"delivery_plan.{approval.status}", entity_type="project",
                 entity_id=project.id, project_id=project.id, after={"version": plan.version, "comment": comment})
    db.commit()
    project_files.sync_quietly(project.id)
    if decision == "request_changes":
        return generate(db, project, actor, feedback=comment, previous=run)
    return None


def refresh_phases(db: Session, project_id: uuid.UUID) -> DeliveryPhase | None:
    """Mark finished phases done (every task of their requirements done) and make the first open phase active."""
    plan = current_plan(db, project_id)
    phases = phases_of(db, plan)
    if not phases:
        return None
    active = None
    for phase in phases:
        if phase.status == "done":
            continue
        own = _phase_tasks(db, phase)
        if phase.status == "active" and own and all(t.status == "done" for t in own):
            phase.status, phase.completed_at = "done", datetime.now(timezone.utc)
            logger.info("%s done: every task of its epics is done", phase.key)
            continue
        if active is None:
            active = phase
            phase.status = "active"
        elif phase.status == "active":
            phase.status = "planned"
    db.commit()
    return active


def add_custom_phase(db: Session, project: Project, actor: str, name: str, goal: str, epic_keys: list[str],
                     exit_criteria: list[str], position: str = "last") -> DeliveryPhase:
    """A delivery phase the owner makes from the epics they choose, added to the approved plan (a new plan when there
    is none). The epics leave the phases (not done) they were in; its sprints are suggested from its open tasks in
    dependency order within the sprint capacity. position: "last" or "next" (before the other open phases)."""
    keys = list(dict.fromkeys(k.upper() for k in epic_keys))
    epics = {f.key: f for f in approved_epics(db, project.id) if f.key in keys}
    unknown = [k for k in keys if k not in epics]
    if unknown:
        raise HTTPException(status_code=409, detail="Not approved epics: " + ", ".join(unknown))
    if not keys:
        raise HTTPException(status_code=422, detail="Choose at least one epic")
    plan = current_plan(db, project.id)
    if plan is None:
        version = (db.scalar(select(func.max(DeliveryPlan.version)).where(DeliveryPlan.project_id == project.id)) or 0) + 1
        plan = DeliveryPlan(project_id=project.id, version=version, status="approved", created_by=actor,
                            summary="Delivery plan made by the owner (custom phases)", risks=[], deferred=[], insights={},
                            sprint_capacity=sprint_capacity(db, project.id), decided_at=datetime.now(timezone.utc))
        db.add(plan)
        db.flush()
    number = _next_phase_number(db, project.id)  # before phases left empty are removed: keys are never reused
    phases = phases_of(db, plan)
    moved = {}
    for other in phases:
        if other.status == "done":
            continue
        left = [k for k in (other.epic_keys or []) if k not in keys]
        if len(left) != len(other.epic_keys or []):
            moved[other.key] = [k for k in other.epic_keys if k in keys]
            other.epic_keys = left
            other.requirement_keys = list(dict.fromkeys(
                db.get(Requirement, f.requirement_id).key for f in approved_epics(db, project.id) if f.key in left))
            if not left:
                db.delete(other)  # nothing left in it
    info = epic_info(db, [epics[k] for k in keys])
    all_tasks = {t: i for e in info.values() for t, i in e["tasks"].items()}
    open_tasks = [t for e in keys for t, i in info[e]["tasks"].items() if i["open"]]
    capacity = plan.sprint_capacity or sprint_capacity(db, project.id)
    suggestions = [{"name": f"Sprint {n}", "goal": goal or name, "rationale": "Open tasks of the chosen epics, in dependency order",
                    "task_keys": group, "points": sum(all_tasks[t]["points"] for t in group)}
                   for n, group in enumerate(_pack(open_tasks, all_tasks, capacity), 1)]
    db.flush()
    remaining = [p for p in phases_of(db, plan)]
    done = [p for p in remaining if p.status == "done"]
    open_phases = [p for p in remaining if p.status != "done"]
    phase = DeliveryPhase(plan_id=plan.id, project_id=project.id, key=f"PH-{number}",
                          position=0, name=(name or "").strip()[:200] or "Custom phase", goal=(goal or "").strip(),
                          rationale=f"Made by {actor} from the chosen epics", exit_criteria=[c for c in exit_criteria if c.strip()],
                          requirement_keys=list(dict.fromkeys(info[k]["requirement"] for k in keys)), epic_keys=keys,
                          sprint_suggestions=suggestions, status="planned")
    db.add(phase)
    ordered = done + ([phase] + open_phases if position == "next" else open_phases + [phase])
    for i, p in enumerate(ordered):
        p.position = i
    record_audit(db, actor=actor, action="delivery_phase.created_custom", entity_type="delivery_phase", entity_id=phase.id,
                 project_id=project.id, after={"key": phase.key, "epics": keys, "moved_from": moved, "position": position})
    db.commit()
    refresh_phases(db, project.id)
    return phase


def complete_phase(db: Session, phase: DeliveryPhase, actor: str) -> DeliveryPhase | None:
    plan = db.get(DeliveryPlan, phase.plan_id)
    if plan.status != "approved":
        raise HTTPException(status_code=409, detail="Only phases of the approved plan can be completed")
    if phase.status != "active":
        raise HTTPException(status_code=409, detail="Only the active phase can be completed")
    phase.status, phase.completed_at = "done", datetime.now(timezone.utc)
    record_audit(db, actor=actor, action="delivery_phase.completed", entity_type="delivery_phase", entity_id=phase.id,
                 project_id=phase.project_id, after={"key": phase.key})
    db.commit()
    return refresh_phases(db, phase.project_id)


def _phase_tasks(db: Session, phase: DeliveryPhase) -> list[Task]:
    ids = phase_feature_ids(db, phase)
    if not ids:
        return []
    return [t for t in db.scalars(select(Task).join(UserStory, UserStory.id == Task.story_id)
                                  .where(UserStory.feature_id.in_(ids))).all() if _live(t)]


def active_phase_scope(db: Session, project_id: uuid.UUID) -> tuple[DeliveryPhase | None, set[uuid.UUID]]:
    """For sprint planning: the active phase and its epics (feature ids); empty when there is no approved plan."""
    phase = refresh_phases(db, project_id)
    if phase is None:
        return None, set()
    return phase, phase_feature_ids(db, phase)


def next_suggestion(db: Session, phase: DeliveryPhase) -> tuple[int, dict] | None:
    """The first suggested sprint of the phase that still has tasks waiting in the backlog."""
    open_keys = {t.key for t in _phase_tasks(db, phase) if _open(t)}
    for index, suggestion in enumerate(phase.sprint_suggestions or []):
        keys = [k for k in suggestion["task_keys"] if k in open_keys]
        if keys:
            return index, {**suggestion, "task_keys": keys}
    return None


def phase_read(db: Session, phase: DeliveryPhase, cards: dict[str, dict]) -> dict:
    own = [cards[k] for k in phase.requirement_keys if k in cards]
    feature_ids = phase_feature_ids(db, phase)
    info = epic_info(db, [f for f in approved_epics(db, phase.project_id) if f.id in feature_ids])
    tasks = {t: i for e in info.values() for t, i in e["tasks"].items()}
    epics = [{"key": k, "title": e["title"], "requirement": e["requirement"], "priority": e["requirement_priority"],
              "points": e["points"], "tasks": len(e["tasks"]),
              "tasks_done": sum(t["status"] == "done" for t in e["tasks"].values())} for k, e in info.items()]
    live = _phase_tasks(db, phase)
    nxt = next_suggestion(db, phase) if phase.status == "active" else None
    suggestions = [{**sg, "index": i, "next": bool(nxt and nxt[0] == i),
                    "tasks": [{"key": k, **{f: tasks[k][f] for f in ("title", "type", "points", "status", "sprint")}}
                              if k in tasks else {"key": k} for k in sg["task_keys"]]}
                   for i, sg in enumerate(phase.sprint_suggestions or [])]
    return {"id": phase.id, "key": phase.key, "position": phase.position, "name": phase.name, "goal": phase.goal,
            "rationale": phase.rationale, "exit_criteria": phase.exit_criteria, "status": phase.status,
            "completed_at": phase.completed_at, "requirements": own, "epics": epics, "sprint_suggestions": suggestions,
            "points": sum(t.estimate_points for t in live), "tasks": len(live),
            "tasks_done": sum(t.status == "done" for t in live)}


def plan_read(db: Session, plan: DeliveryPlan | None, cards: dict[str, dict]) -> dict | None:
    if plan is None:
        return None
    return {"id": plan.id, "version": plan.version, "status": plan.status, "summary": plan.summary,
            "sprint_capacity": plan.sprint_capacity,
            "risks": plan.risks, "deferred": plan.deferred, "insights": plan.insights, "created_by": plan.created_by,
            "created_at": plan.created_at, "decided_at": plan.decided_at, "workflow_run_id": plan.workflow_run_id,
            "phases": [phase_read(db, p, cards) for p in db.scalars(select(DeliveryPhase).where(
                DeliveryPhase.plan_id == plan.id).order_by(DeliveryPhase.position)).all()]}
