"""Tasks done by you with Claude Code (🧑‍💻), reported back to the card so the sprint's progress follows.

    take     the card moves to In progress for Claude Code (assignee claude-code): the sprint run's agents leave it
    report   at the end, Claude Code writes .agent/reports/T-n.json in the project folder (the prompt says how):
             {"task", "status": done|blocked, "summary", "files", "test_command", "tests_passed", "commit",
              "knowledge": [{section, text}], "blocked_reason"}
    watch    the platform reads new reports (every few seconds, and on "Check now"):
             blocked  -> human review with the reason
             done     -> the commit must be on develop (the given one, else the latest commit whose message starts
                         with the task key). A change record is made from it and the card goes to code review: the
                         platform's reviewers and Tester check it like any agent's work. With "trust" chosen, and
                         the report's tests passing, the card is done directly (your decision, recorded).
    found    no report but a commit "T-n: ..." on develop: the card says so and offers to send it to review.

Nothing goes through the network or a token: the report is a file, and Git is the proof. Claude Code's work is on
develop already, so the sprint takes it before its next task (no second merge), and the next version includes it.
"""
import hashlib
import json
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.execution import repo as repos
from app.models.backlog import Task, TaskExecution
from app.models.project import Project
from app.services import task_flow

log = logging.getLogger(__name__)
ASSIGNEE = "claude-code"
AGENT_KEY = "claude_code"
MAX_REPORT = 200_000
CHECK_SECONDS = 15


def reports_dir(project) -> Path:
    from app.services.versions import project_folder
    return project_folder(project) / ".agent" / "reports"


def state(task: Task) -> dict:
    return dict((task.outputs or {}).get("claude_code") or {})


def _save_state(task: Task, **values) -> None:
    task.outputs = {**(task.outputs or {}), "claude_code": {**state(task), **values}}


def view(task: Task) -> dict | None:
    s = state(task)
    if not s or (task.assignee != ASSIGNEE and s.get("status") in (None, "working")):
        return None
    return {k: s.get(k) for k in ("by", "since", "trust", "status", "problem", "found", "commit", "reported_at")}


def take(db: Session, task: Task, actor: str, trust: bool = False) -> dict:
    """You do the task with Claude Code: the card is In progress for claude-code, so no agent takes it meanwhile."""
    if task.status not in ("ready", "in_progress"):
        raise HTTPException(status_code=409, detail=f"{task.key} is {task.status}: take a ready or in-progress task")
    running = db.scalar(select(TaskExecution.id).where(TaskExecution.task_id == task.id,
                                                       TaskExecution.status.in_(("queued", "running"))))
    if running:
        raise HTTPException(status_code=409, detail=f"A developer agent is working on {task.key}; stop it first")
    if task.status == "ready":
        task_flow.transition(db, task, task_flow.Move("in_progress", note=f"Taken to Claude Code by {actor}",
                                                      assignee=ASSIGNEE), actor, commit=False)
    else:
        task.assignee = ASSIGNEE
    _save_state(task, by=actor, since=datetime.now(timezone.utc).isoformat(), trust=bool(trust), status="working",
                problem=None, found=None, report_hash=None)
    db.commit()
    return view(task)


def give_back(db: Session, task: Task, actor: str) -> dict:
    """The agents may take it again."""
    if task.assignee != ASSIGNEE:
        raise HTTPException(status_code=409, detail=f"{task.key} is not with Claude Code")
    task.assignee = None
    _save_state(task, status="given_back")
    db.commit()
    return {"key": task.key, "assignee": None}


# --- reading the reports --------------------------------------------------------------------------------------

def _develop_commit(code: repos.Code, task: Task, given: str | None) -> str | None:
    """The commit of the task on the project folder's develop: the reported one, else the latest whose message starts
    with the task key (or merges its work/T-n branch)."""
    repo = code.target
    if given and isinstance(given, str) and len(given) <= 64:
        sha = repos.git(["rev-parse", "--verify", "--quiet", f"{given}^{{commit}}"], repo, check=False)
        if sha and repos.is_ancestor(repo, sha, repos.DEVELOP):
            return sha
    for line in repos.git(["log", "--format=%H %s", "-n", "200", repos.DEVELOP], repo, check=False).splitlines():
        sha, _, subject = line.partition(" ")
        if subject.startswith(f"{task.key}:") or subject.startswith(f"{task.key} ") or f"work/{task.key}" in subject:
            return sha
    return None


def _change(code: repos.Code, commit: str) -> tuple[str, list[str], str]:
    """(base, changed files, diff) of the commit: a merge against its first parent, else against its parent."""
    repo = code.repo
    parents = repos.git(["rev-list", "--parents", "-n", "1", commit], repo).split()[1:]
    base = parents[0] if parents else commit
    files = [f for f in repos.git(["diff", "--name-only", base, commit], repo).splitlines()
             if f and not repos.is_generated(f)]
    from app.execution import policy
    diff = policy.tail(repos.git(["diff", base, commit, "--", *files], repo, check=False) if files else "", 200_000)
    return base, files, diff


def _worktree_at(code: repos.Code, task: Task, commit: str) -> None:
    """The task's worktree on its branch, at Claude Code's commit: where the reviewers and the Tester look."""
    branch, path = code.task_branch(task.key), code.task_path(task.key)
    with repos.lock_for(code.project_id):
        if path.exists():
            repos.git(["checkout", "--quiet", "-B", branch, commit], path)
            repos.git(["reset", "--hard", "--quiet", commit], path)
        else:
            repos.git(["branch", "-f", branch, commit], code.repo)
    repos.task_worktree(code, task.key, branch)


def _valid_notes(items) -> list[dict]:
    from app.services.project_knowledge import SECTIONS
    out = []
    for n in items if isinstance(items, list) else []:
        if isinstance(n, dict) and n.get("section") in SECTIONS and isinstance(n.get("text"), str) and n["text"].strip():
            out.append({"section": n["section"], "text": n["text"].strip()[:600]})
    return out[:5]


def apply_report(db: Session, project: Project, task: Task, report: dict, actor: str = ASSIGNEE) -> str:
    """Move the card as the report says. Returns what happened (also kept on the card)."""
    from app.core.config import settings
    from app.services import code_parts, project_repo
    if task.status in ("done", "cancelled"):
        return "ignored: the task is already " + task.status
    by = state(task).get("by") or actor
    status = (report.get("status") or "").lower()
    if status == "blocked":
        reason = str(report.get("blocked_reason") or report.get("summary") or "Blocked in Claude Code")[:2000]
        if task.status != "human_review":
            task_flow.transition(db, task, task_flow.Move("human_review", note=f"Claude Code: {reason}"), ASSIGNEE,
                                 commit=False)
        _save_state(task, status="blocked", problem=None, reported_at=datetime.now(timezone.utc).isoformat())
        db.commit()
        return "blocked: moved to human review"
    if status != "done":
        _save_state(task, problem=f"The report's status is {status or 'missing'}: use done or blocked")
        db.commit()
        return "invalid report"
    code = code_parts.code_for_task(db, task)
    commit = _develop_commit(code, task, report.get("commit"))
    if commit is None:
        _save_state(task, problem=f"The report says done, but develop has no commit for {task.key} (the commit "
                                  f"message must start with '{task.key}:'); merge it into develop")
        db.commit()
        return "waiting for the commit"
    if not code.direct:
        problem = project_repo.pull(code)  # the commit into the agents' copy
        if problem:
            _save_state(task, problem=problem)
            db.commit()
            return "the project folder's develop could not be taken"
    if task.status == "ready":
        task_flow.transition(db, task, task_flow.Move("in_progress", note="Done in Claude Code", assignee=ASSIGNEE),
                             ASSIGNEE, commit=False)
    _worktree_at(code, task, commit)
    base, files, diff = _change(code, commit)
    tests_passed = report.get("tests_passed") is True
    test_command = report.get("test_command")
    execution = TaskExecution(
        project_id=task.project_id, task_id=task.id, agent_key=AGENT_KEY, status="succeeded", backend="claude_code",
        branch=code.task_branch(task.key), base_commit=base, commit_sha=commit, changed_files=files, diff=diff,
        test_command=[test_command] if isinstance(test_command, str) and test_command else [],
        test_output="", tests_passed=tests_passed, attempts=1, command_log=[],
        summary=str(report.get("summary") or "")[:8000], known_issues=[str(i)[:500] for i in report.get("known_issues") or []][:20],
        knowledge=_valid_notes(report.get("knowledge")), started_by=by, finished_at=datetime.now(timezone.utc))
    db.add(execution)
    db.flush()
    summary = execution.summary or f"Done in Claude Code ({commit[:8]})"
    if task.status in ("in_progress", "human_review"):
        if task.status == "human_review":
            task_flow.transition(db, task, task_flow.Move("in_progress", note="Done in Claude Code"), ASSIGNEE, commit=False)
        task_flow.transition(db, task, task_flow.Move(
            "code_review", note=f"Claude Code: {summary}"[:2000],
            evidence={"execution_id": str(execution.id), "commit": commit, "tests_passed": tests_passed,
                      "changed_files": files, "by": "claude_code"}), ASSIGNEE, commit=False)
    trusted = state(task).get("trust") and tests_passed
    _save_state(task, status="trusted" if trusted else "in_review", commit=commit, problem=None, found=None,
                reported_at=datetime.now(timezone.utc).isoformat())
    db.commit()
    if trusted:  # your decision when you took it: no platform review
        for to, note, evidence in (
                ("ready_for_testing", f"Trusted Claude Code's result ({by})", None),
                ("testing", "Trusted Claude Code's result", None),
                ("done", "Trusted Claude Code's result: its tests passed",
                 {"tests_passed": True, "report": test_command or "Claude Code", "trusted_by": by})):
            task_flow.transition(db, task, task_flow.Move(to, note=note, evidence=evidence), by)
        return "done (trusted)"
    if settings.auto_quality:
        from app.services import quality
        quality.start_review(db, db.get(Task, task.id), ASSIGNEE)
    return "in code review"


def _read(path: Path) -> tuple[dict | None, str]:
    raw = path.read_bytes()[:MAX_REPORT]
    digest = hashlib.sha256(raw).hexdigest()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, digest
    return (data if isinstance(data, dict) else None), digest


def check_project(db: Session, project: Project) -> list[dict]:
    """Read the project's new reports, and notice Claude Code work committed without one."""
    folder = reports_dir(project)
    done: list[dict] = []
    if folder.is_dir():
        for path in sorted(folder.glob("T-*.json")):
            report, digest = _read(path)
            key = str((report or {}).get("task") or path.stem).upper()
            task = db.scalar(select(Task).where(Task.project_id == project.id, Task.key == key))
            if task is None or state(task).get("report_hash") == digest:
                continue
            if report is None:
                _save_state(task, report_hash=digest, problem=f"{path.name} is not valid JSON")
                db.commit()
                continue
            try:
                result = apply_report(db, project, task, report)
            except (HTTPException, repos.RepoError) as exc:
                db.rollback()
                task = db.get(Task, task.id)
                result = f"failed: {getattr(exc, 'detail', exc)}"
                _save_state(task, problem=str(getattr(exc, "detail", exc))[:1000])
            task = db.get(Task, task.id)
            _save_state(task, report_hash=digest, last_result=result)
            db.commit()
            done.append({"task": key, "result": result})
    _notice_unreported(db, project)
    return done


def _notice_unreported(db: Session, project: Project) -> None:
    from app.services import code_parts
    for task in db.scalars(select(Task).where(Task.project_id == project.id, Task.assignee == ASSIGNEE,
                                              Task.status == "in_progress")):
        s = state(task)
        if s.get("found") or s.get("status") != "working":
            continue
        code = code_parts.code_for_task(db, task)
        if not repos.has_commits(code.target):
            continue
        commit = _develop_commit(code, task, None)
        if commit:
            subject = repos.git(["log", "-1", "--format=%s", commit], code.target, check=False)
            _save_state(task, found={"commit": commit, "subject": subject[:200]})
            db.commit()


def review_found(db: Session, task: Task, actor: str) -> str:
    """Claude Code's commit was found without a report: send it to review."""
    found = state(task).get("found")
    if not found:
        raise HTTPException(status_code=409, detail=f"No Claude Code work found for {task.key}")
    project = db.get(Project, task.project_id)
    _save_state(task, trust=False)
    return apply_report(db, project, task, {"status": "done", "commit": found["commit"], "summary": found["subject"]},
                        actor)


def check_all() -> int:
    from app.services import project_files
    if not project_files.enabled():
        return 0
    count = 0
    with SessionLocal() as db:
        for project in db.scalars(select(Project)):
            try:
                count += len(check_project(db, project))
            except Exception:  # noqa: BLE001  (one project's problem never stops the others)
                db.rollback()
                log.exception("Claude Code reports of %s could not be read", project.id)
    return count


def watch_forever() -> None:
    from app.services import project_files
    if not project_files.enabled():  # (no project folders: nothing to watch; tests start without it)
        return

    def loop():
        while True:
            try:
                check_all()
            except Exception:  # noqa: BLE001
                log.exception("Claude Code watcher")
            time.sleep(CHECK_SECONDS)
    threading.Thread(target=loop, daemon=True, name="claude-code-reports").start()
