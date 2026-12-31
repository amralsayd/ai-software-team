"""Running a sprint with the agents: every task, in dependency order, through development, review and testing.

A task starts when every task it depends on is done; a done task's code is merged into sprint/SP-n, and a dependent
task's worktree starts from that branch, so it is built on top of the work it depends on. Independent tasks run at
the same time (up to EXECUTION_MAX_CONCURRENT). Each task's developer agent is the one assigned on its card, else the
one for its type (a type without one, such as testing, goes to the Backend Developer); its model is the card's,
else the run's.

    start    the sprint starts if it is approved; the run begins
    stop     no new task starts and the developer agents at work are stopped (their tasks stay in progress)
    resume   the run goes on from where it stopped (stopped tasks are taken again)
    restart  from scratch: every task back to ready, its branches removed, sprint/SP-n reset to the base branch

The run waits ("waiting") when nothing can go on without a person (a task in human review, blocked, or depending on
an unfinished task outside the sprint); resume after acting. When every task is done the run has succeeded, and a
new version of the project is made from the sprint when asked.
"""
import logging
import threading
import time
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.llm.catalog import ModelSelection
from app.models.backlog import Sprint, Task, TaskDependency, TaskEvent, TaskExecution
from app.models.project import Project
from app.models.workflow import WorkflowRun
from app.services import console, file_overlap
from app.services.audit import record_audit

log = logging.getLogger(__name__)
WORKFLOW_TYPE = "sprint_run"
POLL_SECONDS = 2.0
STARTABLE = ("ready", "in_progress", "bug_reported")
QUALITY = ("code_review", "ready_for_testing", "testing")  # reviewers and the Tester at work
NEEDS_PERSON = ("human_review", "blocked")
FINISHED = ("done", "cancelled")
_threads: dict[uuid.UUID, threading.Thread] = {}


def latest(db: Session, sprint: Sprint) -> WorkflowRun | None:
    return db.scalar(select(WorkflowRun).where(WorkflowRun.workflow_type == WORKFLOW_TYPE,
                                               WorkflowRun.state_snapshot["sprint_id"].as_string() == str(sprint.id))
                     .order_by(WorkflowRun.created_at.desc()))


def _say(run_id, stream: str, text: str) -> None:
    console.write(run_id, stream, text, "sprint_run")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def took(seconds: float) -> str:
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours} h {minutes:02d} m" if hours else f"{minutes} m {secs:02d} s" if minutes else f"{secs} s"


def child_runs(db: Session, run: WorkflowRun) -> dict[uuid.UUID, str]:
    """The developer, review and test runs made for this sprint run's cards ({run id: task key}): their consoles hold
    the agents' own output, shown in the sprint run's console."""
    sprint = db.get(Sprint, uuid.UUID(run.state_snapshot["sprint_id"]))
    if sprint is None:
        return {}
    keys = set(run.state_snapshot.get("only") or []) or {t.key for t in _tasks(db, sprint)}
    statement = select(WorkflowRun.id, WorkflowRun.state_snapshot["task"].as_string()).where(
        WorkflowRun.project_id == run.project_id, WorkflowRun.workflow_type.in_(("task_execution", "task_review", "task_test")),
        WorkflowRun.created_at >= run.created_at, WorkflowRun.state_snapshot["task"].as_string().in_(keys))
    newest = db.scalar(select(WorkflowRun.id).where(
        WorkflowRun.project_id == run.project_id, WorkflowRun.workflow_type == WORKFLOW_TYPE,
        WorkflowRun.state_snapshot["sprint_id"].as_string() == str(sprint.id)).order_by(WorkflowRun.created_at.desc()).limit(1))
    if run.status not in ("queued", "running", "stopping") and newest != run.id:
        statement = statement.where(WorkflowRun.created_at <= run.updated_at)
    # (the sprint's latest run also shows its cards run on their own afterwards: "Run this card", a retry)
    return {rid: key for rid, key in db.execute(statement).all()}


def working_card(db: Session, children: dict[uuid.UUID, str]) -> str | None:
    """The card an agent is working on now (its newest active run), or None."""
    if not children:
        return None
    return db.scalar(select(WorkflowRun.state_snapshot["task"].as_string()).where(
        WorkflowRun.id.in_(list(children)), WorkflowRun.status.in_(("queued", "running", "stopping")))
        .order_by(WorkflowRun.created_at.desc()).limit(1))


def all_timing(db: Session, sprint: Sprint) -> dict:
    """Each card's times from the sprint's runs (the latest run that took a card wins)."""
    timing = {}
    for snapshot in db.scalars(select(WorkflowRun.state_snapshot).where(
            WorkflowRun.workflow_type == WORKFLOW_TYPE, WorkflowRun.state_snapshot["sprint_id"].as_string() == str(sprint.id))
            .order_by(WorkflowRun.created_at)):
        timing.update((snapshot or {}).get("timing") or {})
    return timing


def card_times(timing: dict, key: str) -> dict:
    """When a run started a card, when it finished, and how long it took (so far, while it is going)."""
    timing = timing.get(key)
    if not timing:
        return {"started_at": None, "finished_at": None, "seconds": None}
    start = datetime.fromisoformat(timing["start"])
    end = datetime.fromisoformat(timing["end"]) if timing.get("end") else None
    return {"started_at": timing["start"], "finished_at": timing.get("end"),
            "seconds": round(((end or _now()) - start).total_seconds(), 1)}


def _tasks(db: Session, sprint: Sprint) -> list[Task]:
    return list(db.scalars(select(Task).where(Task.sprint_id == sprint.id).order_by(Task.position, Task.key)).all())


def order(db: Session, tasks: list[Task]) -> list[Task]:
    """Dependencies first (within the sprint), then backlog order."""
    ids = {t.id for t in tasks}
    deps = {t.id: {d for d in db.scalars(select(TaskDependency.depends_on_id).where(TaskDependency.task_id == t.id))
                   if d in ids} for t in tasks}
    result, placed = [], set()
    pending = sorted(tasks, key=lambda t: int(t.key.split("-")[1]))
    while pending:
        ready = [t for t in pending if deps[t.id] <= placed] or pending[:1]
        result.append(ready[0])
        placed.add(ready[0].id)
        pending.remove(ready[0])
    return result


def _quality_running(db: Session, task: Task) -> bool:
    from app.models.backlog import TaskReview, TestRun
    return bool(db.scalar(select(TaskReview.id).where(TaskReview.task_id == task.id, TaskReview.status == "running").limit(1))
                or db.scalar(select(TestRun.id).where(TestRun.task_id == task.id,
                                                      TestRun.status.in_(("queued", "running"))).limit(1)))


def _in_pipeline(db: Session, task: Task) -> bool:
    """The card is somewhere between development and done (an agent works on it, or it waits for review or test)."""
    return bool(_running_execution(db, task)) or task.status in QUALITY


def _running_execution(db: Session, task: Task) -> TaskExecution | None:
    return db.scalar(select(TaskExecution).where(TaskExecution.task_id == task.id,
                                                 TaskExecution.status.in_(("queued", "running"))))


def task_agents(db: Session, task: Task) -> list[dict]:
    """Every agent call made on a task (developer, reviewers, Tester), oldest first, with its model and time."""
    from app.models.agent import AgentRun
    run_ids = db.scalars(select(WorkflowRun.id).where(
        WorkflowRun.project_id == task.project_id, WorkflowRun.workflow_type.in_(("task_execution", "task_review", "task_test")),
        WorkflowRun.state_snapshot["task"].as_string() == task.key)).all()
    if not run_ids:
        return []
    calls = db.scalars(select(AgentRun).where(AgentRun.workflow_run_id.in_(run_ids)).order_by(AgentRun.created_at)).all()
    return [{"agent_run_id": a.id, "agent_key": a.agent_key, "model": a.model_name, "provider": a.model_provider,
             "status": a.status, "started_at": a.started_at,
             "seconds": round((a.finished_at - a.started_at).total_seconds(), 1) if a.finished_at and a.started_at else None}
            for a in calls]


def plan_view(db: Session, sprint: Sprint) -> list[dict]:
    """The tasks in the order the run takes them, with what each waits for and the agents that worked on it."""
    from app.services import execution, task_flow
    from app.services import code_parts
    project = db.get(Project, sprint.project_id)
    view = []
    timing = all_timing(db, sprint)
    tasks = order(db, _tasks(db, sprint))
    run = latest(db, sprint)
    status = {t.key: t.status for t in tasks}
    held = {k: v for k, v in ((run.state_snapshot or {}).get("held") or {}).items()
            if run.status in ("running", "waiting") and status.get(v.get("by")) not in FINISHED} if run else {}
    for task in tasks:
        spec = execution.agent_for(task, fallback=True)
        waiting = [t.key for t in task_flow.blocked_by(db, task)]
        view.append({"key": task.key, "title": task.title, "type": task.type, "status": task.status,
                     "agent": spec.key if spec else None, "agent_label": spec.display_name if spec else None,
                     "assigned": bool((task.agent_choice or {}).get("agent")), "model": (task.agent_choice or {}).get("model"),
                     "waits_for": waiting, "agents": task_agents(db, task), **card_times(timing, task.key),
                     "same_files_as": held.get(task.key) if task.status in STARTABLE else None,
                     "part": (code_parts.part_named(project, task.part)["name"] if len(code_parts.parts(project)) > 1 else None)})
    return view


def start(db: Session, sprint: Sprint, actor: str, models: ModelSelection | None, make_version: bool,
          parallel: bool = False, pause_each: bool = False, only: list[str] | None = None) -> WorkflowRun:
    """parallel: independent cards at the same time (else one card at a time, each through development, review and
    testing before the next); pause_each: stop after every finished card so the owner can look before the next;
    only: run just these cards (their dependencies must be done)."""
    from app.services import sprints
    current = latest(db, sprint)
    if current is not None and current.status in ("running", "stopping"):
        raise HTTPException(status_code=409, detail="The sprint is already running")
    if sprint.status == "approved":
        sprints.start(db, sprint, actor)
    if sprint.status != "active":
        raise HTTPException(status_code=409, detail="Only an approved or active sprint can run")
    if models is not None:  # every agent on the sprint's tasks uses them (developers, reviewers, Tester)
        sprint.models = models.model_dump(mode="json")
    run = WorkflowRun(project_id=sprint.project_id, workflow_type=WORKFLOW_TYPE, status="running",
                      current_step="running", state_snapshot={
                          "sprint_id": str(sprint.id), "sprint_key": sprint.key, "actor": actor,
                          "models": (models or ModelSelection()).model_dump(mode="json"),
                          "make_version": make_version and not only, "seen": {}, "message": "",
                          "parallel": parallel, "pause_each": pause_each,
                          "only": [k.upper() for k in only] if only else None})
    db.add(run)
    db.flush()
    record_audit(db, actor=actor, action="sprint.run_started", entity_type="sprint", entity_id=sprint.id,
                 project_id=sprint.project_id, after={"workflow_run_id": str(run.id), "make_version": make_version})
    db.commit()
    mode = (f"only {', '.join(only)}" if only else "every card") + (", independent cards in parallel" if parallel
                                                                    else ", one card at a time") + (", pausing after each card" if pause_each else "")
    _say(run.id, "info", f"▶ {sprint.key} runs: {mode}; each card through development, review and testing")
    _launch(run.id)
    return run


def _launch(run_id: uuid.UUID) -> None:
    thread = threading.Thread(target=loop, args=(run_id,), daemon=True, name=f"sprint-run-{str(run_id)[:8]}")
    _threads[run_id] = thread
    thread.start()


def stop(db: Session, run: WorkflowRun, actor: str) -> WorkflowRun:
    from app.services import execution
    if run.status not in ("running", "waiting"):
        raise HTTPException(status_code=409, detail="The sprint is not running")
    sprint = db.get(Sprint, uuid.UUID(run.state_snapshot["sprint_id"]))
    stopped = []
    db.refresh(run, with_for_update={"key_share": True})  # the run loop cannot save over this
    for task in _tasks(db, sprint):
        ex = _running_execution(db, task)
        if ex is not None:
            execution.stop(db, ex, actor)
            stopped.append(task.key)
    run.status = "stopping" if run.status == "running" else "paused"
    run.state_snapshot = {**run.state_snapshot, "stopped_by": actor, "message": f"Stopped by {actor}"}
    record_audit(db, actor=actor, action="sprint.run_stopped", entity_type="sprint", entity_id=sprint.id,
                 project_id=sprint.project_id, after={"stopped_agents": stopped})
    db.commit()
    _say(run.id, "stderr", f"⏸ Stop requested by {actor}" + (f"; stopping the agents on {', '.join(stopped)}" if stopped else ""))
    return run


def resume(db: Session, run: WorkflowRun, actor: str) -> WorkflowRun:
    if run.status not in ("paused", "waiting", "failed"):
        raise HTTPException(status_code=409, detail="Only a stopped or waiting sprint run can resume")
    sprint = db.get(Sprint, uuid.UUID(run.state_snapshot["sprint_id"]))
    if sprint.status == "approved":
        from app.services import sprints
        sprints.start(db, sprint, actor)
    if sprint.status != "active":
        raise HTTPException(status_code=409, detail="The sprint is not active")
    run.status, run.current_step = "running", "running"
    run.state_snapshot = {**run.state_snapshot, "message": "", "resumed_by": actor}
    db.commit()
    _say(run.id, "info", f"▶ Resumed by {actor}")
    _launch(run.id)
    return run


def restart(db: Session, sprint: Sprint, actor: str) -> dict:
    """Every task of the sprint back to ready and its code started again from the base branch (the previous version)."""
    from app.execution import repo as repos
    from app.models.project import Project
    from app.services import task_outputs
    current = latest(db, sprint)
    if current is not None and current.status in ("running", "stopping"):
        raise HTTPException(status_code=409, detail="Stop the sprint run first")
    tasks = [t for t in _tasks(db, sprint) if t.status != "cancelled"]
    busy = [t.key for t in tasks if _running_execution(db, t) or _quality_running(db, t)]
    if busy:
        raise HTTPException(status_code=409, detail="Agents are still working on " + ", ".join(busy) + "; stop them first")
    if sprint.status not in ("approved", "active"):
        raise HTTPException(status_code=409, detail="Only an approved or active sprint can be restarted")
    project = db.get(Project, sprint.project_id)
    arabic = project.language == "ar"
    note = "أُعيد السبرنت من البداية" if arabic else f"{sprint.key} restarted from scratch"
    for task in tasks:  # (a task already ready gets the event too: it marks the start of the new round of work)
        db.add(TaskEvent(project_id=task.project_id, task_id=task.id, from_status=task.status, to_status="ready",
                         actor=actor, note=note, evidence={}))
        task.status, task.assignee, task.previous_status, task.status_reason = "ready", None, None, note
        outputs = dict(task.outputs or {})
        outputs.pop("development", None)
        task.outputs = outputs
    try:
        from app.services import code_parts
        base = repos.DEVELOP
        for code in code_parts.all_codes(project):
            if repos.has_commits(code.repo):
                repos.reset_sprint(code, sprint.key, [t.key for t in tasks if code_parts.part_named(project, t.part)["name"] == code.part])
    except repos.RepoError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"The sprint's code could not be reset: {exc}") from exc
    if current is not None and current.status not in ("succeeded",):
        current.status, current.current_step = "superseded", "done"
    record_audit(db, actor=actor, action="sprint.restarted", entity_type="sprint", entity_id=sprint.id,
                 project_id=sprint.project_id, after={"tasks": [t.key for t in tasks], "base": base})
    db.commit()
    for task in tasks:
        task_outputs.refresh(db, task)
    return {"tasks": [t.key for t in tasks], "base": base}


# Saves to a run lock its row with FOR NO KEY UPDATE: two saves cannot overlap (Stop's message is never lost), and
# console lines (which reference the run) can still be written meanwhile.
def _patch(db: Session, run: WorkflowRun, status: str | None = None, **values) -> bool:
    """Save into the run's latest state (another request may have changed it meanwhile, e.g. Stop). A new status is
    not set when the run is being stopped. Returns False when the run is no longer running."""
    db.refresh(run, with_for_update={"key_share": True})  # locked until the commit: no save in between is lost
    run.state_snapshot = {**(run.state_snapshot or {}), **values}
    stopped = run.status in ("stopping", "paused") and status != "paused"
    if status and not stopped:
        run.status, run.current_step = status, status
    db.commit()
    return not stopped


def _log_changes(db: Session, run: WorkflowRun, sprint: Sprint) -> dict:
    """Log every task whose status changed since the last look; returns the statuses seen."""
    db.expire_all()
    db.refresh(run, with_for_update={"key_share": True})  # a real locked read, held until the commit below
    seen = dict(run.state_snapshot.get("seen") or {})
    timing = dict(run.state_snapshot.get("timing") or {})
    for task in order(db, _tasks(db, sprint)):
        before = seen.get(task.key)
        if before != task.status:
            seen[task.key] = task.status
            if before is not None:
                mark = {"done": "✔", "human_review": "⚠", "bug_reported": "🐞", "code_review": "🔎", "testing": "🧪"}.get(task.status, "•")
                extra = f" (merged into sprint/{sprint.key})" if task.status == "done" else (
                    f": {task.status_reason[:200]}" if task.status in NEEDS_PERSON and task.status_reason else "")
                card = timing.get(task.key)
                if card and not card.get("end") and task.status in FINISHED + NEEDS_PERSON:
                    card = timing[task.key] = {**card, "end": _now().isoformat()}
                    extra += f" · {took((datetime.fromisoformat(card['end']) - datetime.fromisoformat(card['start'])).total_seconds())}"
                elif card and not card.get("end") and task.status in QUALITY + ("bug_reported",):
                    extra += f" · {took((_now() - datetime.fromisoformat(card['start'])).total_seconds())} so far"
                _say(run.id, "ok" if task.status == "done" else "stderr" if task.status in NEEDS_PERSON else "info",
                     f"{mark} {task.key} {before.replace('_', ' ')} → {task.status.replace('_', ' ')}{extra}")
    run.state_snapshot = {**run.state_snapshot, "seen": seen, "timing": timing}
    db.commit()
    return seen


def _step(db: Session, run: WorkflowRun) -> bool:
    """One look at the sprint: start what can start, log what changed. Returns False when the run ends."""
    from app.services import execution, task_flow
    sprint = db.get(Sprint, uuid.UUID(run.state_snapshot["sprint_id"]))
    seen = _log_changes(db, run, sprint)
    run = db.get(WorkflowRun, run.id)
    state = run.state_snapshot
    only = set(state.get("only") or [])
    tasks = [t for t in order(db, _tasks(db, sprint)) if not only or t.key in only]
    finished_now = [k for k, v in seen.items() if ":" not in k and v in FINISHED + NEEDS_PERSON
                    and k not in (state.get("reported") or []) and (not only or k in only)]
    if state.get("pause_each") and finished_now and (state.get("reported") is not None):
        reported = [*(state.get("reported") or []), *finished_now]
        if [t for t in tasks if t.status not in FINISHED]:  # cards remain: pause so the owner can look
            if _patch(db, run, "paused", reported=reported, message=f"{', '.join(finished_now)} finished; check "
                      f"{'it' if len(finished_now) == 1 else 'them'}, then resume for the next card"):
                _say(run.id, "stderr", f"⏸ Paused after {', '.join(finished_now)}: check the result, then resume for the next card")
            return False
        _patch(db, run, reported=reported)
    elif state.get("reported") is None:  # the first look: what is finished already does not count
        _patch(db, run, reported=[k for k, v in seen.items() if ":" not in k and v in FINISHED + NEEDS_PERSON])
    open_tasks = [t for t in tasks if t.status not in FINISHED]
    if not open_tasks:
        return _finish(db, run, sprint)
    _restart_lost_quality(db, run, open_tasks, seen)
    running = [t for t in open_tasks if _running_execution(db, t)]
    if state.get("parallel"):
        capacity = max(1, settings.execution_max_concurrent) - len(running)
    else:  # one card at a time: the next starts when the current one is done (or needs a person)
        capacity = 0 if any(_in_pipeline(db, t) for t in open_tasks) else 1
    models = None  # execution.start takes the sprint's models (and each task's own)
    started = []
    held, looked = {}, capacity > 0
    for task in open_tasks:
        if capacity <= 0:
            break
        if task.status not in STARTABLE or _running_execution(db, task) or task_flow.blocked_by(db, task):
            continue
        if task.status == "in_progress" and task.assignee and task.assignee not in execution.DEV_BY_KEY:
            continue  # a person works on it
        if state.get("parallel"):  # not two cards on the same files at once (they would conflict when merged)
            working = [t for t in _tasks(db, sprint) if t.status not in FINISHED and _in_pipeline(db, t)]
            try:
                same = file_overlap.holder(db, task, working)
            except Exception:  # noqa: BLE001  (the check must not stop the run)
                log.exception("Files of %s were not compared", task.key)
                same = None
            if same:
                held[task.key] = {"by": same[0], "files": same[1]}
                if (state.get("held") or {}).get(task.key) != held[task.key]:
                    _say(run.id, "info", f"⏸ {task.key} waits for {same[0]}: both change "
                                         f"{', '.join(same[1][:3])}{' …' if len(same[1]) > 3 else ''} "
                                         f"(it starts when {same[0]} is done, on top of its code)")
                continue
        seen = _log_changes(db, run, sprint)  # its dependencies' "done" is logged before it starts
        task = db.get(Task, task.id)
        try:
            ex = execution.start(db, task, state.get("actor", "system"), models, fallback=True, sprint_run_id=str(run.id))
        except HTTPException as exc:
            db.rollback()
            reason = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
            if seen.get(f"{task.key}:why") != reason:
                seen[f"{task.key}:why"] = reason
                run = db.get(WorkflowRun, run.id)
                _patch(db, run, seen=seen)
                _say(run.id, "stderr", f"{task.key} cannot start: {reason}")
            if not state.get("parallel"):
                break  # one card at a time: it may be moving on just now; look again before starting another
            continue
        run = db.get(WorkflowRun, run.id)
        timing = dict(run.state_snapshot.get("timing") or {})
        if task.key not in timing or timing[task.key].get("end"):  # (a card taken again after a person acted starts anew)
            timing[task.key] = {"start": _now().isoformat()}
            _patch(db, run, timing=timing)
        spec = execution.agent_for(db.get(Task, task.id), fallback=True)
        waited = [d for d in db.scalars(select(Task.key).join(TaskDependency, TaskDependency.depends_on_id == Task.id)
                                        .where(TaskDependency.task_id == task.id))]
        _say(run.id, "info", f"▶ {task.key} → {spec.display_name}"
                             + (f" (after {', '.join(waited)})" if waited else "") + f" · execution {str(ex.id)[:8]}")
        started.append(task.key)
        capacity -= 1
        if not state.get("parallel"):
            break
    db.expire_all()
    run = db.get(WorkflowRun, run.id)
    if looked and (run.state_snapshot.get("held") or {}) != held:
        _patch(db, run, held=held)  # (kept as it was when no card could be looked at)
    open_tasks = [t for t in order(db, _tasks(db, sprint)) if t.status not in FINISHED and (not only or t.key in only)]
    working = [t.key for t in open_tasks if _running_execution(db, t) or (t.status in QUALITY and settings.auto_quality)]
    if working or started or not open_tasks:  # (nothing open any more: the next look finishes the run)
        return True
    # a card finished just now and another can start: take it on the next look rather than waiting
    if any(t.status in STARTABLE and not task_flow.blocked_by(db, t) and not seen.get(f"{t.key}:why") and t.key not in held
           and execution.agent_for(t, fallback=True) is not None
           and not (t.status == "in_progress" and t.assignee and t.assignee not in execution.DEV_BY_KEY)
           for t in open_tasks):
        return True
    # nothing runs and nothing can start: a person is needed
    needs = []
    for t in open_tasks:
        if t.status in NEEDS_PERSON:
            needs.append(f"{t.key} is in {t.status.replace('_', ' ')}")
        elif t.status in QUALITY:
            needs.append(f"{t.key} waits for review or testing (automatic quality is off)")
        elif (waiting := task_flow.blocked_by(db, t)):
            needs.append(f"{t.key} waits for {', '.join(w.key for w in waiting)}")
        elif t.key in held:
            needs.append(f"{t.key} waits for {held[t.key]['by']} (same files)")
        elif seen.get(f"{t.key}:why"):
            needs.append(f"{t.key} cannot start: {seen[f'{t.key}:why']}")
        else:
            needs.append(f"{t.key} is {t.status.replace('_', ' ')}")
    message = "Waiting for a person: " + "; ".join(needs)
    if _patch(db, run, "waiting", message=message):
        _say(run.id, "stderr", f"⏳ {message}. Act on them, then resume.")
    return False


LOST_AFTER_SECONDS = 20  # (a developer agent that just finished starts the review itself)


def _restart_lost_quality(db: Session, run: WorkflowRun, open_tasks: list[Task], seen: dict) -> None:
    """A card in review or testing with no reviewer or Tester at work (a server restart ended them) would wait for
    ever: its review or tests start again."""
    from app.services import quality
    if not settings.auto_quality:
        return
    for task in open_tasks:
        if task.status not in QUALITY or _running_execution(db, task) or _quality_running(db, task):
            continue
        last = db.scalar(select(TaskEvent.created_at).where(TaskEvent.task_id == task.id)
                         .order_by(TaskEvent.created_at.desc()).limit(1))
        if last and (_now() - last).total_seconds() < LOST_AFTER_SECONDS:
            continue
        what = "review" if task.status == "code_review" else "tests"
        try:
            if task.status == "code_review":
                quality.start_review(db, task, run.state_snapshot.get("actor", "system"))
            else:
                quality.start_test(db, task, run.state_snapshot.get("actor", "system"))
        except HTTPException as exc:
            db.rollback()
            reason = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
            if seen.get(f"{task.key}:why") != reason:
                seen[f"{task.key}:why"] = reason
                _patch(db, db.get(WorkflowRun, run.id), seen=seen)
                _say(run.id, "stderr", f"{task.key}: its {what} could not start again: {reason}")
            continue
        _say(run.id, "info", f"↻ {task.key}: its {what} had stopped (no agent at work); started again")


def _finish(db: Session, run: WorkflowRun, sprint: Sprint) -> bool:
    """Every task is done: make the new version when asked, then the run has succeeded."""
    _log_changes(db, run, sprint)  # the last task's "done", when it finished in this very look
    run = db.get(WorkflowRun, run.id)
    only = run.state_snapshot.get("only")
    if only:
        run.status, run.current_step = "succeeded", "done"
        run.state_snapshot = {**run.state_snapshot, "message": f"{', '.join(only)} finished",
                              "finished_at": datetime.now(timezone.utc).isoformat()}
        db.commit()
        _say(run.id, "ok", f"✔ {', '.join(only)} finished")
        return False
    _say(run.id, "ok", f"✔ Every task of {sprint.key} is done")
    from app.services import code_parts
    for line in code_parts.finish_sprint(db.get(Project, sprint.project_id), sprint.key):
        stream, text = line.split(":", 1)
        _say(run.id, stream, f"🔀 {text}")
    version_name = None
    if run.state_snapshot.get("make_version"):
        run.current_step = "version"
        run.state_snapshot = {**run.state_snapshot, "message": "Making the new version…"}
        db.commit()
        try:
            from app.services import versions
            version = versions.create(db, sprint.project_id, run.state_snapshot.get("actor", "system"),
                                      sprint_keys=[sprint.key], name=None, notes=f"Made by the run of {sprint.key}",
                                      wait=True)
            version_name = version["name"]
            _say(run.id, "ok" if version["status"] == "ready" else "error",
                 f"📦 Version {version['name']}: {version['status']}" + (f" · {version['error']}" if version.get("error") else ""))
        except HTTPException as exc:
            _say(run.id, "error", f"The new version could not be made: {exc.detail}")
    run = db.get(WorkflowRun, run.id)
    run.status, run.current_step = "succeeded", "done"
    run.state_snapshot = {**run.state_snapshot, "message": "Every task is done" + (f"; version {version_name}" if version_name else ""),
                          "version": version_name, "finished_at": datetime.now(timezone.utc).isoformat()}
    db.commit()
    return False


def loop(run_id: uuid.UUID) -> None:
    try:
        while True:
            with SessionLocal() as db:
                run = db.get(WorkflowRun, run_id)
                if run is None:
                    return
                if run.status == "stopping":
                    sprint = db.get(Sprint, uuid.UUID(run.state_snapshot["sprint_id"]))
                    if not any(_running_execution(db, t) for t in _tasks(db, sprint)):
                        run.status, run.current_step = "paused", "paused"
                        db.commit()
                        _say(run_id, "stderr", "⏸ Stopped; resume to go on")
                        return
                elif run.status != "running":
                    return
                elif not _step(db, run):
                    db.refresh(run)
                    if run.status != "stopping":
                        return
            time.sleep(POLL_SECONDS)
    except Exception as exc:  # keep a record; the run can resume
        log.exception("Sprint run %s failed", run_id)
        with SessionLocal() as db:
            run = db.get(WorkflowRun, run_id)
            if run is not None:
                run.status, run.current_step = "failed", "done"
                run.state_snapshot = {**run.state_snapshot, "message": f"Unexpected error: {exc}"}
                db.commit()
        _say(run_id, "error", f"The sprint run stopped on an error: {exc}; resume to go on")
    finally:
        _threads.pop(run_id, None)


def summary(db: Session, run: WorkflowRun | None) -> dict | None:
    if run is None:
        return None
    s = run.state_snapshot
    return {"id": run.id, "status": run.status, "message": s.get("message", ""), "make_version": s.get("make_version"),
            "parallel": s.get("parallel", True), "pause_each": s.get("pause_each", False), "only": s.get("only"),
            "version": s.get("version"), "created_at": run.created_at, "actor": s.get("actor")}


def recover_interrupted() -> int:
    """A server restart ends the loops: running sprint runs become paused (resume them)."""
    with SessionLocal() as db:
        runs = db.scalars(select(WorkflowRun).where(WorkflowRun.workflow_type == WORKFLOW_TYPE,
                                                    WorkflowRun.status.in_(("running", "stopping")))).all()
        for run in runs:
            run.status, run.current_step = "paused", "paused"
            run.state_snapshot = {**run.state_snapshot, "message": "Paused by a server restart; resume to go on"}
        db.commit()
        return len(runs)
