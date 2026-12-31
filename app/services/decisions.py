"""A person's decision on a task in human review, so the sprint can go on.

An agent moves a task to human review when it cannot go on by itself: the tests still fail, review and testing sent it
back too many times, or the developer agent could not run. The person then decides:

    accept     the task is done as it is: its committed work is merged into sprint/SP-n (with "include the latest
               attempt", the developer's last, uncommitted attempt is committed first)
    send_back  back to the developer agent, with the person's note as its instructions; the count of failed
               review/test rounds starts again
    backlog    out of the sprint
    cancel     cancelled
    reopen     (a done task, while its sprint is active) back to the developer agent with the note: it is done again,
               e.g. in the project's new technology; once done again it goes into the next version

When the sprint's run is waiting for a person, it resumes by itself after the decision, so the next tasks start and,
when every task is done, the sprint finishes and a version can be made.
"""
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.execution import repo as repos
from app.models.backlog import Sprint, Task, TaskExecution
from app.services import task_flow

ACTIONS = {"accept": "done", "send_back": "in_progress", "backlog": "backlog", "cancel": "cancelled",
           "reopen": "in_progress"}


def _committed(db: Session, task: Task) -> TaskExecution | None:
    return db.scalar(task_flow.this_cycle(
        select(TaskExecution).where(TaskExecution.task_id == task.id, TaskExecution.commit_sha.is_not(None)),
        TaskExecution.created_at, db, task).order_by(TaskExecution.created_at.desc()))


def _workspace(db: Session, task: Task) -> repos.TaskWorkspace | None:
    from app.services import code_parts
    try:
        return code_parts.code_for_task(db, task).workspace(task.key)
    except (repos.RepoError, OSError):
        return None


def _pending_files(ws: repos.TaskWorkspace | None) -> list[str]:
    """Files the developer's last attempt changed and did not commit (its tests failed)."""
    if ws is None:
        return []
    try:
        lines = repos.git(["status", "--porcelain", "--untracked-files=all"], ws.root).splitlines()
    except (repos.RepoError, OSError, Exception):  # noqa: BLE001  (a broken worktree: nothing to offer)
        return []
    return [line[3:].strip() for line in lines if line.strip()][:200]


def view(db: Session, task: Task) -> dict | None:
    """What the decision box on the card shows."""
    if task.status != "human_review":
        return None
    from app.services import quality, sprint_run
    committed = _committed(db, task)
    pending = _pending_files(_workspace(db, task))
    sprint = db.get(Sprint, task.sprint_id) if task.sprint_id else None
    run = sprint_run.latest(db, sprint) if sprint else None
    return {"reason": task.status_reason or "", "committed": committed.commit_sha if committed else None,
            "committed_at": committed.created_at if committed else None,
            "pending_files": pending, "can_accept": bool(committed or pending),
            "failed_rounds": quality.failed_rounds(db, task), "assignee": task.assignee,
            "run_waiting": bool(run and run.status == "waiting")}


def decide(db: Session, task: Task, action: str, note: str, actor: str, include_latest: bool = False,
           assignee: str | None = None) -> dict:
    if action not in ACTIONS:
        raise HTTPException(status_code=422, detail=f"Unknown decision {action!r}")
    if action == "reopen":
        if task.status != "done":
            raise HTTPException(status_code=409, detail=f"Only a done task can be reopened ({task.key} is {task.status})")
    elif task.status != "human_review":
        raise HTTPException(status_code=409, detail=f"{task.key} is not in human review (it is {task.status})")
    note = (note or "").strip()
    evidence = None
    if action == "reopen":
        sprint = db.get(Sprint, task.sprint_id) if task.sprint_id else None
        if not note:
            raise HTTPException(status_code=422, detail={"message": f"{task.key} cannot be reopened",
                                                         "problems": ["Say what is to be done again"]})
        if sprint is None or sprint.status != "active":
            raise HTTPException(status_code=409, detail=f"{task.key} can be reopened while its sprint is active")
        evidence = {"reopened_by_person": actor}
    elif action == "accept":
        if not note:
            raise HTTPException(status_code=422, detail={"message": f"{task.key} cannot be accepted",
                                                         "problems": ["Say why you accept it as it is"]})
        commit = None
        if include_latest:
            ws = _workspace(db, task)
            if ws is not None and _pending_files(ws):
                from app.execution import policy
                try:
                    commit = ws.commit(f"{task.key}: latest attempt, accepted by {actor}")
                except policy.PolicyError as exc:
                    raise HTTPException(status_code=409, detail={"message": f"{task.key} cannot be accepted as it is",
                                                                 "problems": [str(exc), "Send it back to the developer "
                                                                              "to combine the changes, or fix the "
                                                                              "files with Claude Code"]}) from exc
                if commit:
                    latest = db.scalar(select(TaskExecution).where(TaskExecution.task_id == task.id)
                                       .order_by(TaskExecution.created_at.desc()))
                    if latest is not None and latest.commit_sha is None:
                        latest.commit_sha = commit
                        latest.known_issues = [*(latest.known_issues or []), f"Accepted by {actor} with failing tests"]
                    db.flush()
        if _committed(db, task) is None:
            raise HTTPException(status_code=422, detail={"message": f"{task.key} cannot be accepted", "problems": [
                "The developer agent has not produced any code for it yet: send it back or cancel it"]})
        evidence = {"accepted_by_person": actor, "include_latest_attempt": bool(include_latest), "commit": commit,
                    "tests_passed": False}
    elif action == "send_back" and not note:
        raise HTTPException(status_code=422, detail={"message": f"{task.key} cannot go back",
                                                     "problems": ["Tell the developer what to do"]})
    elif action == "cancel" and not note:
        raise HTTPException(status_code=422, detail={"message": f"{task.key} cannot be cancelled",
                                                     "problems": [task_flow.NOTE_REQUIRED["cancelled"]]})
    sprint = db.get(Sprint, task.sprint_id) if task.sprint_id else None  # (back to the backlog leaves the sprint)
    task_flow.transition(db, task, task_flow.Move(ACTIONS[action], note=note, assignee=assignee, evidence=evidence), actor)
    return {"resumed": _resume(db, sprint, actor)}


def _resume(db: Session, sprint: Sprint | None, actor: str) -> bool:
    """The sprint's run waits for a person: after the decision it goes on (and waits again if another card still
    needs one)."""
    from app.services import sprint_run
    if sprint is None:
        return False
    run = sprint_run.latest(db, sprint)
    if run is None or run.status != "waiting":
        return False
    try:
        sprint_run.resume(db, run, actor)
    except HTTPException:
        return False
    return True
