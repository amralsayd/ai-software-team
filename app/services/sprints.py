"""Sprints: planning by the Scrum Master, approval, start, completion, and the board.

    plan -> (agent) proposed -> approve: selected tasks move to ready (Definition of Ready checked)
                             -> request changes: re-plan with your comment
                             -> reject: sprint cancelled
    approved -> start (one active sprint per project) -> complete: unfinished tasks return to the backlog
"""
import json
import logging
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.context import fit as fit_context
from app.agents.runner import AgentFailed, run_agent
from app.agents.sprint_specs import SPRINT_PLANNER, check_plan
from app.db.session import SessionLocal
from app.llm.catalog import ModelSelection
from app.models.backlog import Sprint, Task, TaskDependency, TaskEvent
from app.models.project import Project, Requirement
from app.models.workflow import Approval, WorkflowRun
from app.models.agent import AgentRun
from app.services import provenance, task_flow
from app.services.audit import record_audit

logger = logging.getLogger(__name__)
WORKFLOW_TYPE = "sprint_planning"
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="sprint")
REQ_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
STORY_RANK = {"must": 0, "should": 1, "could": 2, "wont": 3}


def candidates(db: Session, project_id: uuid.UUID) -> list[Task]:
    """Approved tasks waiting in the backlog, outside any sprint; only the active delivery phase's, when there is an
    approved delivery plan and that phase still has tasks in the backlog."""
    tasks = list(db.scalars(select(Task).where(Task.project_id == project_id, Task.status == "backlog",
                                               Task.sprint_id.is_(None)).order_by(Task.key)).all())
    phase, feature_ids = phase_scope(db, project_id)
    own = [t for t in tasks if t.story.feature_id in feature_ids] if phase else []
    return own or tasks


def phase_scope(db: Session, project_id: uuid.UUID):
    from app.services import delivery
    return delivery.active_phase_scope(db, project_id)


def _phase_lines(db: Session, project_id: uuid.UUID, tasks: list[Task]) -> list[str]:
    from app.services import delivery
    phase, feature_ids = phase_scope(db, project_id)
    if phase is None:
        return []
    scoped = bool(tasks) and all(t.story.feature_id in feature_ids for t in tasks)
    lines = ["", f"# Delivery phase {phase.key}: {phase.name}", f"Goal: {phase.goal}",
             f"Epics: {', '.join(phase.epic_keys) or '–'} (requirements {', '.join(phase.requirement_keys)})",
             "Exit criteria:" + "".join(f"\n- {c}" for c in phase.exit_criteria),
             "The candidates are this phase's tasks; plan the sprint toward its goal." if scoped else
             "This phase has no tasks left in the backlog, so every approved task is a candidate."]
    suggestion = delivery.next_suggestion(db, phase)
    if suggestion:
        _, sg = suggestion
        lines += ["", f"# The Delivery Planner's suggestion for the next sprint: {sg['name']}", f"Goal: {sg['goal']}",
                  f"Tasks: {', '.join(sg['task_keys'])}", f"Why: {sg['rationale']}",
                  "Start from this suggestion; change it only for a reason you state (capacity, dependencies, value)."]
    return lines


def from_suggestion(db: Session, project: Project, phase, index: int, actor: str) -> Sprint:
    """A sprint proposal made from the Delivery Planner's suggestion, waiting for approval like any sprint plan
    (only the suggested tasks still in the backlog are taken)."""
    from app.services import delivery
    suggestions = phase.sprint_suggestions or []
    if not 0 <= index < len(suggestions):
        raise HTTPException(status_code=404, detail="Suggested sprint not found")
    if db.scalar(select(Sprint).where(Sprint.project_id == project.id, Sprint.status.in_(("planning", "proposed")))):
        raise HTTPException(status_code=409, detail="A sprint plan is already waiting; decide on it first")
    suggestion = suggestions[index]
    open_keys = {t.key for t in candidates(db, project.id)} | {t.key for t in delivery._phase_tasks(db, phase) if delivery._open(t)}
    selected = [k for k in suggestion["task_keys"] if k in open_keys]
    if not selected:
        raise HTTPException(status_code=409, detail="Every task of this suggestion is already planned or done")
    tasks = {t.key: t for t in db.scalars(select(Task).where(Task.project_id == project.id, Task.key.in_(selected)))}
    points = sum(tasks[k].estimate_points for k in selected)
    plan = delivery.current_plan(db, project.id)
    capacity = max(points, (plan.sprint_capacity if plan else None) or points)
    db.get(Project, project.id, with_for_update=True)
    key = _next_key(db, project.id)
    sprint = Sprint(project_id=project.id, key=key, name=suggestion["name"][:200] or key, capacity_points=capacity,
                    length_days=14, status="proposed", goal=suggestion["goal"])
    db.add(sprint)
    db.flush()
    output = {"goal": suggestion["goal"], "selected_task_keys": selected, "excluded": [], "risks": [],
              "rationale": f"From the delivery plan ({phase.key}, suggested sprint {index + 1}): {suggestion['rationale']}"}
    run = WorkflowRun(project_id=project.id, workflow_type=WORKFLOW_TYPE, status="awaiting_approval",
                      current_step="human_approval",
                      state_snapshot={"sprint_id": str(sprint.id), "actor": actor, "feedback": None,
                                      "outputs": {"scrum_master": output}, "warnings": {}, "selected": selected,
                                      "points": points, "models": ModelSelection().model_dump(mode="json"),
                                      "source": {"phase": phase.key, "suggestion": index}})
    db.add(run)
    db.flush()
    sprint.workflow_run_id = run.id
    db.add(Approval(project_id=project.id, workflow_run_id=run.id, approval_type="SPRINT_PLAN",
                    requested_by="delivery_planner", status="pending",
                    requested_data={"sprint": sprint.key, "goal": sprint.goal, "tasks": selected, "points": points,
                                    "capacity": capacity, "from_phase": phase.key}))
    record_audit(db, actor=actor, action="sprint.proposed_from_plan", entity_type="sprint", entity_id=sprint.id,
                 project_id=project.id, after={"key": key, "phase": phase.key, "suggestion": index, "tasks": selected})
    db.commit()
    return sprint


def expand_selection(db: Session, project_id: uuid.UUID, epic_keys: list[str], story_keys: list[str],
                     task_keys: list[str]) -> tuple[list[Task], list[str]]:
    """Tasks of the chosen epics, stories and tasks that can go into a sprint (approved, in the backlog, outside any
    sprint), in backlog order; and why the others cannot."""
    from app.models.backlog import Feature, UserStory
    chosen: dict[str, Task] = {}
    problems: list[str] = []
    for key in dict.fromkeys(k.upper() for k in epic_keys):
        epic = db.scalar(select(Feature).where(Feature.project_id == project_id, Feature.key == key))
        if epic is None or epic.status != "approved":
            problems.append(f"{key} is not an approved epic")
            continue
        chosen.update({t.key: t for s in epic.stories for t in s.tasks})
    for key in dict.fromkeys(k.upper() for k in story_keys):
        story = db.scalar(select(UserStory).where(UserStory.project_id == project_id, UserStory.key == key))
        if story is None or story.status != "approved":
            problems.append(f"{key} is not an approved story")
            continue
        chosen.update({t.key: t for t in story.tasks})
    explicit = set()
    for key in dict.fromkeys(k.upper() for k in task_keys):
        task = db.scalar(select(Task).where(Task.project_id == project_id, Task.key == key))
        if task is None:
            problems.append(f"{key} is not a task of this project")
            continue
        chosen[key] = task
        explicit.add(key)
    ready, skipped = [], []
    for key, task in chosen.items():
        if task.status == "backlog" and task.sprint_id is None:
            ready.append(task)
        elif key in explicit:  # asked by name: say why it cannot go in
            where = f" (in {db.get(Sprint, task.sprint_id).key})" if task.sprint_id else ""
            problems.append(f"{key} is {task.status.replace('_', ' ')}{where}, not waiting in the backlog")
        else:
            skipped.append(key)  # part of a chosen epic or story but started, planned or done: left as it is
    ready.sort(key=lambda t: int(t.key.split("-")[1]))
    return ready, problems


def create_custom(db: Session, project: Project, actor: str, name: str, goal: str, epic_keys: list[str],
                  story_keys: list[str], task_keys: list[str], length_days: int, capacity: int | None) -> tuple[Sprint, dict]:
    """A sprint the owner builds from the epics, stories and tasks they choose. It is approved at once (the owner made
    the decision) and its tasks move to ready; a task whose definition of ready is incomplete stays in the backlog,
    and tasks depending on unfinished tasks outside the sprint are reported."""
    tasks, problems = expand_selection(db, project.id, epic_keys, story_keys, task_keys)
    if problems:
        raise HTTPException(status_code=409, detail="; ".join(problems))
    if not tasks:
        raise HTTPException(status_code=409, detail="None of the chosen items has a task waiting in the backlog")
    points = sum(t.estimate_points for t in tasks)
    db.get(Project, project.id, with_for_update=True)
    key = _next_key(db, project.id)
    sprint = Sprint(project_id=project.id, key=key, name=(name or "").strip()[:200] or key, goal=(goal or "").strip(),
                    capacity_points=max(capacity or 0, points), length_days=length_days, status="approved")
    db.add(sprint)
    db.flush()
    arabic = project.language == "ar"
    planned, not_ready = [], []
    for task in tasks:
        task.sprint_id = sprint.id
        reasons = task_flow.guard(db, task, task_flow.Move("ready"))
        if reasons:
            not_ready.append({"task": task.key, "problems": reasons})
            task.sprint_id = None
            continue
        note = f"ضمن سبرنت مخصص {sprint.key}" if arabic else f"Planned into the custom sprint {sprint.key}"
        task_flow.transition(db, task, task_flow.Move("ready", note=note), actor, commit=False)
        planned.append(task.key)
    if not planned:
        db.rollback()
        raise HTTPException(status_code=409, detail="No chosen task is ready: " + "; ".join(
            f"{n['task']}: {', '.join(n['problems'])}" for n in not_ready))
    inside = set(planned)
    waiting = []
    for task in tasks:
        if task.key not in inside:
            continue
        for dep in db.scalars(select(Task).join(TaskDependency, TaskDependency.depends_on_id == Task.id)
                              .where(TaskDependency.task_id == task.id)).all():
            if dep.status != "done" and dep.key not in inside:
                waiting.append({"task": task.key, "depends_on": dep.key, "status": dep.status})
    record_audit(db, actor=actor, action="sprint.created_custom", entity_type="sprint", entity_id=sprint.id,
                 project_id=project.id, after={"key": key, "tasks": planned, "points": points,
                                               "chosen": {"epics": epic_keys, "stories": story_keys, "tasks": task_keys},
                                               "not_ready": not_ready, "waiting_on": waiting})
    db.commit()
    return sprint, {"planned": planned, "points": sum(t.estimate_points for t in tasks if t.key in inside),
                    "not_ready": not_ready, "waiting_on": waiting}


def _candidate_info(db: Session, tasks: list[Task]) -> dict[str, dict]:
    info = {}
    for task in tasks:
        deps = db.scalars(select(Task).join(TaskDependency, TaskDependency.depends_on_id == Task.id)
                          .where(TaskDependency.task_id == task.id)).all()
        story = task.story
        requirement = db.get(Requirement, story.feature.requirement_id)
        info[task.key] = {"points": task.estimate_points, "type": task.type, "title": task.title,
                          "story": story.key, "story_priority": story.priority, "requirement": requirement.key,
                          "requirement_priority": requirement.priority,
                          "depends_on": [{"key": d.key, "status": d.status} for d in deps]}
    return info


def velocity(db: Session, project_id: uuid.UUID) -> int | None:
    """Points finished in the last completed sprint (done tasks keep their sprint)."""
    last = db.scalar(select(Sprint).where(Sprint.project_id == project_id, Sprint.status == "completed")
                     .order_by(Sprint.created_at.desc()))
    if last is None:
        return None
    return db.scalar(select(func.coalesce(func.sum(Task.estimate_points), 0))
                     .where(Task.sprint_id == last.id, Task.status == "done")) or 0


# Problems that make a plan unusable even after the repair attempt (a missing exclusion reason is only a warning).
BLOCKING = ("but the capacity is", "neither done nor selected", "is not a candidate task", "selected more than once")


def _next_key(db: Session, project_id: uuid.UUID) -> str:
    keys = db.scalars(select(Sprint.key).where(Sprint.project_id == project_id)).all()
    numbers = [int(m.group(1)) for k in keys if (m := re.fullmatch(r"SP-(\d+)", k))]
    return f"SP-{max(numbers, default=0) + 1}"


def build_context(project: Project, sprint: Sprint, info: dict, state: dict, past_velocity: int | None,
                  phase_lines: list[str] | None = None) -> str:
    from app.i18n import language_line
    lines = [f"# Sprint {sprint.key}: {sprint.name}", f"Capacity: {sprint.capacity_points} points; length {sprint.length_days} days",
             f"Previous velocity: {past_velocity} points" if past_velocity is not None else "Previous velocity: unknown (first sprint)",
             *(phase_lines or []),
             "", "# Candidate tasks (approved backlog)", "```json", fit_context(info, 80000)[0], "```"]
    if state.get("feedback"):
        lines += ["", "# Feedback from the project owner on the previous plan (address all of it)", state["feedback"]]
    return language_line(project.language) + "\n".join(lines) + "\n\nProduce your output now."


def plan(db: Session, project: Project, actor: str, name: str | None, capacity: int, length_days: int,
         models: ModelSelection | None = None, sprint: Sprint | None = None, feedback: str | None = None) -> Sprint:
    if sprint is None:
        if db.scalar(select(Sprint).where(Sprint.project_id == project.id, Sprint.status.in_(("planning", "proposed")))):
            raise HTTPException(status_code=409, detail="A sprint plan is already waiting; decide on it first")
        if not candidates(db, project.id):
            raise HTTPException(status_code=409, detail="No approved tasks in the backlog to plan")
        db.get(Project, project.id, with_for_update=True)
        key = _next_key(db, project.id)
        sprint = Sprint(project_id=project.id, key=key, name=name or key, capacity_points=capacity,
                        length_days=length_days, status="planning")
        db.add(sprint)
        db.flush()
    run = WorkflowRun(project_id=project.id, workflow_type=WORKFLOW_TYPE, status="queued", current_step="scrum_master",
                      state_snapshot={"sprint_id": str(sprint.id), "actor": actor, "feedback": feedback, "outputs": {},
                                      "warnings": {}, "models": (models or ModelSelection()).model_dump(mode="json")})
    db.add(run)
    db.flush()
    sprint.workflow_run_id, sprint.status = run.id, "planning"
    record_audit(db, actor=actor, action="sprint.planning", entity_type="sprint", entity_id=sprint.id,
                 project_id=project.id, after={"key": sprint.key, "capacity": sprint.capacity_points, "feedback": feedback})
    db.commit()
    _executor.submit(run_planning, run.id)
    return sprint


def run_planning(run_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        run = db.get(WorkflowRun, run_id)
        sprint = db.get(Sprint, uuid.UUID(run.state_snapshot["sprint_id"]))
        project = db.get(Project, sprint.project_id)
        try:
            run.status = "running"
            db.commit()
            tasks = candidates(db, project.id)
            info = _candidate_info(db, tasks)
            models = ModelSelection.model_validate(run.state_snapshot.get("models") or {})
            output, warnings = run_agent(
                db, SPRINT_PLANNER, project_id=project.id, workflow_run_id=run.id,
                user_message=build_context(project, sprint, info, run.state_snapshot, velocity(db, project.id),
                                           _phase_lines(db, project.id, tasks)),
                validate=lambda out: check_plan(out, info, sprint.capacity_points), choice=models.choice_for("scrum_master"))
            blocking = [w for w in warnings if any(marker in w for marker in BLOCKING)]
            if blocking:
                raise AgentFailed("scrum_master", "; ".join(blocking))
            selected = [k for k in dict.fromkeys(output.selected_task_keys) if k in info]
            run.state_snapshot = {**run.state_snapshot, "outputs": {"scrum_master": output.model_dump(mode="json")},
                                  "warnings": {"scrum_master": warnings}, "selected": selected,
                                  "points": sum(info[k]["points"] for k in selected)}
            sprint.goal, sprint.status = output.goal, "proposed"
            db.add(Approval(project_id=project.id, workflow_run_id=run.id, approval_type="SPRINT_PLAN",
                            requested_by="scrum_master", status="pending",
                            requested_data={"sprint": sprint.key, "goal": output.goal, "tasks": selected,
                                            "points": run.state_snapshot["points"], "capacity": sprint.capacity_points}))
            run.status, run.current_step = "awaiting_approval", "human_approval"
            db.commit()
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            message = f"{exc.agent_key} failed: {exc.message}" if isinstance(exc, AgentFailed) else "Unexpected error; see server logs"
            if not isinstance(exc, AgentFailed):
                logger.exception("Sprint planning %s failed", run_id)
            run = db.get(WorkflowRun, run_id)
            run.status = "failed"
            run.state_snapshot = {**run.state_snapshot, "error": message}
            db.get(Sprint, uuid.UUID(run.state_snapshot["sprint_id"])).status = "planning"
            db.commit()


def decide(db: Session, approval: Approval, decision: str, comment: str | None, actor: str) -> tuple[Sprint, list[dict]]:
    if approval.status != "pending":
        raise HTTPException(status_code=409, detail="This approval has already been decided")
    if decision == "request_changes" and not (comment or "").strip():
        raise HTTPException(status_code=422, detail="Describe the changes you want in 'comment'")
    run = db.get(WorkflowRun, approval.workflow_run_id)
    sprint = db.get(Sprint, uuid.UUID(run.state_snapshot["sprint_id"]))
    project = db.get(Project, sprint.project_id)
    arabic = project.language == "ar"
    if decision != "approve" and (comment or "").strip():
        from app.services.skills import feedback_from_decision
        feedback_from_decision(db, run, decision, comment)
    approval.status = {"approve": "approved", "reject": "rejected", "request_changes": "changes_requested"}[decision]
    approval.decision, approval.decided_by, approval.decided_at = comment, actor, datetime.now(timezone.utc)
    run.status, run.current_step = approval.status, "done"
    not_ready: list[dict] = []
    if decision == "approve":
        sprint.status = "approved"
        for key in run.state_snapshot.get("selected", []):
            task = db.scalar(select(Task).where(Task.project_id == project.id, Task.key == key))
            if task is None or task.status != "backlog":
                continue
            task.sprint_id = sprint.id
            problems = task_flow.guard(db, task, task_flow.Move("ready"))
            if problems:
                not_ready.append({"task": key, "problems": problems})
                task.sprint_id = None
                continue
            note = f"ضمن خطة {sprint.key}" if arabic else f"Planned into {sprint.key}"
            task_flow.transition(db, task, task_flow.Move("ready", note=note), actor, commit=False)
    elif decision == "reject":
        sprint.status = "cancelled"
    record_audit(db, actor=actor, action=f"sprint.{approval.status}", entity_type="sprint", entity_id=sprint.id,
                 project_id=project.id, after={"comment": comment, "not_ready": not_ready})
    db.commit()
    if decision == "request_changes":
        plan(db, project, actor, None, sprint.capacity_points, sprint.length_days,
             ModelSelection.model_validate(run.state_snapshot.get("models") or {}), sprint=sprint, feedback=comment)
    return sprint, not_ready


def delete(db: Session, sprint: Sprint, actor: str, force: bool = False) -> dict:
    """Delete a sprint. Its tasks that are not done go back to the backlog; done tasks keep their status when their
    code is in a version (the sprint is history), else they would lose it: refused unless `force` (then they go back
    to the backlog to be done again). Its branches and worktrees are removed; a sprint plan waiting for approval is
    withdrawn. Refused while agents work on it."""
    from app.execution import repo as repos
    from app.models.backlog import TaskExecution
    from app.services import sprint_run, task_outputs, versions
    run = sprint_run.latest(db, sprint)
    if run is not None and run.status in ("running", "stopping"):
        raise HTTPException(status_code=409, detail="The sprint is running; stop it first")
    tasks = list(db.scalars(select(Task).where(Task.sprint_id == sprint.id)).all())
    busy = [t.key for t in tasks if db.scalar(select(TaskExecution.id).where(
        TaskExecution.task_id == t.id, TaskExecution.status.in_(("queued", "running"))).limit(1))]
    if busy:
        raise HTTPException(status_code=409, detail="Agents are working on " + ", ".join(busy) + "; stop them first")
    released = versions.released_keys(db, sprint.project_id)
    unreleased_done = sorted((t.key for t in tasks if t.status == "done" and t.key not in released),
                             key=lambda k: int(k.split("-")[1]))
    if unreleased_done and not force:
        raise HTTPException(status_code=409, detail="Done tasks whose code is in no version yet would lose it: "
                                                    + ", ".join(unreleased_done)
                                                    + ". Make a version first, or delete anyway (they go back to the backlog)")
    project = db.get(Project, sprint.project_id)
    arabic = project.language == "ar"
    note = f"حُذف {sprint.key}؛ أُعيدت إلى القائمة" if arabic else f"{sprint.key} was deleted; back to the backlog"
    back, kept = [], []
    for task in tasks:
        if task.status in ("done",) and task.key in released or task.status == "cancelled":
            task.sprint_id = None  # its code is in a version: it stays done
            kept.append(task.key)
            continue
        db.add(TaskEvent(project_id=task.project_id, task_id=task.id, from_status=task.status, to_status="backlog",
                         actor=actor, note=note, evidence={}))
        task.status, task.sprint_id, task.assignee, task.previous_status, task.status_reason = "backlog", None, None, None, note
        outputs = dict(task.outputs or {})
        outputs.pop("development", None)
        task.outputs = outputs
        back.append(task.key)
    if sprint.workflow_run_id:
        approval = db.scalar(select(Approval).where(Approval.workflow_run_id == sprint.workflow_run_id,
                                                    Approval.status == "pending"))
        if approval is not None:
            approval.status, approval.decided_by = "superseded", actor
    try:
        from app.services import code_parts
        for code in code_parts.all_codes(project):
            if repos.has_commits(code.repo):
                repos.reset_sprint(code, sprint.key, back)
                repos.remove_sprint(code, sprint.key)
    except repos.RepoError as exc:
        logger.warning("Branches of %s could not be removed: %s", sprint.key, exc)
    key = sprint.key
    record_audit(db, actor=actor, action="sprint.deleted", entity_type="sprint", entity_id=sprint.id,
                 project_id=sprint.project_id, after={"key": key, "back_to_backlog": back, "kept_done": kept,
                                                      "forced": bool(unreleased_done)})
    db.delete(sprint)
    db.commit()
    for task in [t for t in tasks if t.key in back]:
        task_outputs.refresh(db, task)
    return {"deleted": key, "back_to_backlog": sorted(back, key=lambda k: int(k.split("-")[1])),
            "kept_done": sorted(kept, key=lambda k: int(k.split("-")[1]))}


def start(db: Session, sprint: Sprint, actor: str) -> Sprint:
    if sprint.status != "approved":
        raise HTTPException(status_code=409, detail="Only an approved sprint can start")
    if db.scalar(select(Sprint).where(Sprint.project_id == sprint.project_id, Sprint.status == "active")):
        raise HTTPException(status_code=409, detail="Another sprint is active; complete it first")
    sprint.status = "active"
    sprint.start_date = datetime.now(timezone.utc)
    sprint.end_date = sprint.start_date + timedelta(days=sprint.length_days)
    record_audit(db, actor=actor, action="sprint.started", entity_type="sprint", entity_id=sprint.id,
                 project_id=sprint.project_id, after={"key": sprint.key})
    db.commit()
    return sprint


def complete(db: Session, sprint: Sprint, actor: str) -> tuple[Sprint, list[str]]:
    if sprint.status != "active":
        raise HTTPException(status_code=409, detail="Only the active sprint can be completed")
    arabic = db.get(Project, sprint.project_id).language == "ar"
    returned = []
    for task in db.scalars(select(Task).where(Task.sprint_id == sprint.id).order_by(Task.id)).all():
        if task.status in ("done", "cancelled"):
            continue
        returned.append(task.key)
        db.add(TaskEvent(project_id=task.project_id, task_id=task.id, from_status=task.status, to_status="backlog",
                         actor=actor, evidence={},
                         note=f"انتهى {sprint.key}؛ أُعيدت إلى القائمة" if arabic else f"{sprint.key} completed; returned to the backlog"))
        task.status, task.sprint_id, task.assignee, task.previous_status = "backlog", None, None, None
    returned.sort(key=lambda k: int(k.split("-")[1]))
    from app.services import code_parts
    joined = code_parts.finish_sprint(db.get(Project, sprint.project_id), sprint.key)
    sprint.status = "completed"
    record_audit(db, actor=actor, action="sprint.completed", entity_type="sprint", entity_id=sprint.id,
                 project_id=sprint.project_id, after={"returned_to_backlog": returned, "develop": joined})
    db.commit()
    return sprint, returned


def summary(db: Session, sprint: Sprint) -> dict:
    tasks = db.scalars(select(Task).where(Task.sprint_id == sprint.id).order_by(Task.key)).all()
    counts: dict[str, int] = {}
    for t in tasks:
        counts[t.status] = counts.get(t.status, 0) + 1
    run = db.get(WorkflowRun, sprint.workflow_run_id) if sprint.workflow_run_id else None
    approval = db.scalar(select(Approval).where(Approval.workflow_run_id == run.id)) if run else None
    plan_out = (run.state_snapshot.get("outputs") or {}).get("scrum_master") if run else None
    agent_run = db.scalar(select(AgentRun.id).where(AgentRun.workflow_run_id == run.id)
                          .order_by(AgentRun.created_at.desc())) if run else None
    return {"id": sprint.id, "key": sprint.key, "name": sprint.name, "goal": sprint.goal, "status": sprint.status,
            "capacity_points": sprint.capacity_points, "length_days": sprint.length_days,
            "start_date": sprint.start_date, "end_date": sprint.end_date,
            "planned_points": sum(t.estimate_points for t in tasks),
            "done_points": sum(t.estimate_points for t in tasks if t.status == "done"),
            "status_counts": counts, "task_keys": [t.key for t in tasks],
            "plan": {"workflow_run_id": run.id, "status": run.status, "error": run.state_snapshot.get("error"),
                     "selected": run.state_snapshot.get("selected", []), "points": run.state_snapshot.get("points"),
                     "output": plan_out, "approval_id": approval.id if approval and approval.status == "pending" else None,
                     "feedback": run.state_snapshot.get("feedback"),
                     "produced_by": provenance.lookup(db, [agent_run]).get(agent_run) if agent_run else None} if run else None}


def recover_interrupted() -> int:
    with SessionLocal() as db:
        runs = db.scalars(select(WorkflowRun).where(WorkflowRun.workflow_type == WORKFLOW_TYPE,
                                                    WorkflowRun.status.in_(("queued", "running")))).all()
        for run in runs:
            run.status = "failed"
            run.state_snapshot = {**run.state_snapshot, "error": "Interrupted by a server restart; re-plan the sprint"}
        db.commit()
        return len(runs)
