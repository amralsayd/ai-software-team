"""The task state machine: the only place a task's status changes.

    backlog -> ready -> in_progress -> code_review -> ready_for_testing -> testing -> done
                            ^              |                                  |
                            +-- changes ---+            bug_reported <--------+
    any open status -> blocked (back to where it was) | human_review | cancelled

Agents (later) and people (now) both call transition(); the guards below enforce the Definition of Ready
and the Definition of Done, whoever is moving the task. Every change is recorded as a TaskEvent.
"""
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.backlog import Sprint, Task, TaskDependency, TaskEvent
from app.services.audit import record_audit

OPEN = {"backlog", "ready", "in_progress", "code_review", "ready_for_testing", "testing", "bug_reported", "human_review"}
TRANSITIONS = {
    "backlog": {"ready", "blocked", "cancelled"},
    "ready": {"in_progress", "backlog", "blocked", "cancelled"},
    "in_progress": {"code_review", "blocked", "human_review", "cancelled"},
    "code_review": {"in_progress", "ready_for_testing", "human_review"},
    "ready_for_testing": {"testing", "in_progress"},
    "testing": {"done", "bug_reported", "human_review"},
    "bug_reported": {"in_progress", "human_review"},
    "human_review": {"in_progress", "done", "backlog", "cancelled"},  # done: a person accepts it as it is
    "blocked": {"unblock", "cancelled"},
    "cancelled": {"backlog"},
    "done": {"in_progress"},  # a person reopens it (app/services/decisions.py), e.g. to redo it in another technology
}
NOTE_REQUIRED = {"code_review": "Describe what changed", "bug_reported": "Describe the bug: steps, expected, actual",
                 "blocked": "Say what blocks the task", "cancelled": "Say why the task is cancelled",
                 "human_review": "Say what needs a human decision"}


@dataclass
class Move:
    to: str
    note: str = ""
    assignee: str | None = None
    evidence: dict | None = None


def cycle_start(db: Session, task: Task):
    """When the task's current round of work began: the last time it went back to the backlog (a sprint deleted, a
    task taken out) or into a sprint as ready (planned, or its sprint restarted from scratch). Retries, reviews, test
    runs, bugs and the developer's runs before it belong to an earlier sprint and no longer count. None: never."""
    from sqlalchemy import func, or_, and_
    return db.scalar(select(func.max(TaskEvent.created_at)).where(
        TaskEvent.task_id == task.id,
        or_(TaskEvent.to_status == "backlog", and_(TaskEvent.to_status == "ready", TaskEvent.from_status != "blocked"))))


def this_cycle(query, column, db: Session, task: Task):
    """Only the rows of the task's current round of work (column: their created_at)."""
    start = cycle_start(db, task)
    return query.where(column >= start) if start is not None else query


def blocked_by(db: Session, task: Task) -> list[Task]:
    """Dependencies that are not done yet."""
    return list(db.scalars(select(Task).join(TaskDependency, TaskDependency.depends_on_id == Task.id)
                           .where(TaskDependency.task_id == task.id, Task.status != "done")).all())


def definition_of_ready(db: Session, task: Task) -> list[str]:
    story = task.story
    problems = []
    if not task.description.strip():
        problems.append("The task has no description")
    if not task.acceptance_criteria:
        problems.append("The task has no acceptance criteria")
    if not any(c.kind == "functional" for c in story.criteria):
        problems.append(f"Story {story.key} has no functional acceptance criteria")
    if task.type in ("frontend", "ux") and story.ux_spec is None:
        problems.append(f"Story {story.key} has no UX specification")
    if not story.test_scenarios:
        problems.append(f"Story {story.key} has no test scenarios")
    sprint = db.get(Sprint, task.sprint_id) if task.sprint_id else None
    if sprint is None or sprint.status not in ("approved", "active"):
        problems.append("The task is not in an approved or active sprint")
    return problems


def _passed_review(db: Session, task: Task) -> bool:
    return db.scalar(select(TaskEvent.id).where(TaskEvent.task_id == task.id, TaskEvent.from_status == "code_review",
                                                TaskEvent.to_status == "ready_for_testing")) is not None


def guard(db: Session, task: Task, move: Move) -> list[str]:
    problems = []
    if move.to in NOTE_REQUIRED and not move.note.strip():
        problems.append(NOTE_REQUIRED[move.to])
    if move.to == "ready":
        problems += definition_of_ready(db, task)
    if move.to == "in_progress":
        if not (move.assignee or task.assignee):
            problems.append("Assign the task (an agent or a person) before starting it")
        waiting = blocked_by(db, task)
        if waiting:
            problems.append("Blocked by unfinished dependencies: " + ", ".join(t.key for t in waiting))
    if move.to == "testing" and not task.story.test_scenarios:
        problems.append(f"Story {task.story.key} has no test scenarios to run")
    if task.status == "done" and move.to == "in_progress" and not (move.evidence or {}).get("reopened_by_person"):
        problems.append("Reopen it from the task card (say what is to be done again)")
    if move.to == "done" and task.status == "human_review":  # a person accepts it as it is (app/services/decisions.py)
        if not (move.evidence or {}).get("accepted_by_person"):
            problems.append("Accept it from the decision box on the card (say why you accept it as it is)")
        if not move.note.strip():
            problems.append("Say why you accept it as it is")
    elif move.to == "done":  # Definition of Done
        if not (move.evidence or {}).get("tests_passed"):
            problems.append("Record the test result: evidence.tests_passed must be true")
        if not _passed_review(db, task):
            problems.append("The task has not passed code review")
    return problems


def allowed(task: Task) -> list[str]:
    """The moves offered on the board (reopening a done task is done from its card, with a note)."""
    return sorted(TRANSITIONS.get(task.status, set()) - ({"in_progress"} if task.status == "done" else set()))


def transition(db: Session, task: Task, move: Move, actor: str, commit: bool = True) -> Task:
    if move.to not in TRANSITIONS.get(task.status, set()):
        raise HTTPException(status_code=409, detail=f"{task.key} cannot move from {task.status} to {move.to}. "
                                                    f"Allowed: {', '.join(allowed(task)) or 'none'}")
    problems = guard(db, task, move)
    if problems:
        raise HTTPException(status_code=422, detail={"message": f"{task.key} cannot move to {move.to}",
                                                     "problems": problems})
    before = task.status
    target = move.to
    if target == "done":  # the task's commits join the sprint branch; a conflict stops the move (409)
        from app.services.execution import integrate
        integrate(db, task)
    if target == "blocked":
        task.previous_status = before
    if target == "unblock":
        target, task.previous_status = task.previous_status or "backlog", None
    if move.assignee:
        task.assignee = move.assignee
    if target == "backlog":
        task.sprint_id = None
    task.status = target
    task.status_reason = move.note or None
    db.add(TaskEvent(project_id=task.project_id, task_id=task.id, from_status=before, to_status=target, actor=actor,
                     note=move.note, evidence=move.evidence or {}))
    if target == "done":
        _close_finished(task)
        from app.services import project_knowledge as knowledge  # the developer's notes join the project knowledge
        knowledge.on_done(db, task)
    if target in ("done", "cancelled"):  # the agents' read-only copy of its branch is not needed any more
        from app.llm import reading
        from app.models.project import Project
        try:
            reading.drop_snapshot(db.get(Project, task.project_id), task.key)
        except OSError:
            pass
    if before == "done":  # reopened: its story (and feature) are open again
        if task.story.status == "done":
            task.story.status = "approved"
        if task.story.feature.status == "done":
            task.story.feature.status = "approved"
    record_audit(db, actor=actor, action="task.moved", entity_type="task", entity_id=task.id, project_id=task.project_id,
                 before={"status": before}, after={"status": target, "note": move.note, "assignee": task.assignee})
    if commit:
        db.commit()
    from app.services import project_docs
    project_docs.touch(task.project_id)  # analysis/ and docs/ of the project folder show the new status
    return task


def _close_finished(task: Task) -> None:
    """A story is done when all its tasks are; a feature when all its stories are (BR-04)."""
    story = task.story
    if all(t.status in ("done", "cancelled") for t in story.tasks):
        story.status = "done"
        feature = story.feature
        if all(s.status == "done" for s in feature.stories):
            feature.status = "done"
