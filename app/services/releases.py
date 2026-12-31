"""Release a sprint: the done tasks on sprint/SP-n reach the base branch through a reviewed pull request.

    prepare  -> DevOps Engineer (Dockerfile, CI) -> every task's tests on the sprint branch -> secret scan
             -> release notes -> RELEASE approval (a person)
    approve  -> push sprint/SP-n to ai-team/sp-n (never the base branch) -> issues (optional) -> pull request
             -> watch the PR's CI checks -> all green -> MERGE approval (a person)
    approve  -> merge through the pull request (GitHub API) -> merged

Mode "simulation" uses the development repository as the remote: nothing leaves the machine. Mode "github" needs
an HTTPS GitHub repository and a stored token with contents and pull-request write access.
"""
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.release_specs import DEVOPS_ENGINEER, check_devops, scan_secrets
from app.agents.runner import AgentFailed, run_agent
from app.core.config import settings
from app.db.session import SessionLocal
from app.execution import policy, repo as repos, sandbox
from app.i18n import language_line
from app.models.backlog import Bug, Release, Sprint, Task, TaskExecution, TestRun, UserStory
from app.models.credential import RepositoryCredential
from app.models.project import Project
from app.models.workflow import Approval, WorkflowRun
from app.release import github
from app.services.audit import record_audit

log = logging.getLogger(__name__)
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="release")
OPEN = ("preparing", "awaiting_approval", "publishing", "checks_pending", "ci_failed", "awaiting_merge", "merging")


def _sprint_workspace(project_id: uuid.UUID, sprint: Sprint) -> repos.TaskWorkspace:
    from app.services import code_parts
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        path = code_parts.code(project).sprint_path(sprint.key)
    if not path.exists():
        raise HTTPException(status_code=409, detail=f"{sprint.key} has no code yet: no task was done by an agent")
    return repos.TaskWorkspace(path, sprint.key, f"sprint/{sprint.key}")


def _done_tasks(db: Session, sprint: Sprint) -> list[Task]:
    return list(db.scalars(select(Task).where(Task.sprint_id == sprint.id, Task.status == "done").order_by(Task.position)))


def prepare(db: Session, sprint: Sprint, actor: str, *, target: str = "simulation", repository_url: str | None = None,
            credential_id: uuid.UUID | None = None, base_branch: str | None = None, create_issues: bool = False) -> Release:
    project = db.get(Project, sprint.project_id)
    if sprint.status not in ("active", "completed"):
        raise HTTPException(status_code=409, detail="Only an active or completed sprint can be released")
    if db.scalar(select(Release.id).where(Release.sprint_id == sprint.id, Release.status.in_(OPEN))):
        raise HTTPException(status_code=409, detail=f"A release of {sprint.key} is already in progress")
    done = _done_tasks(db, sprint)
    if not done:
        raise HTTPException(status_code=409, detail=f"{sprint.key} has no done tasks to release")
    _sprint_workspace(project.id, sprint)
    repository = None
    if target == "github":
        try:
            repository = github.parse_repository(repository_url or project.repository_url or "")
        except github.GitHubError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        credential_id = credential_id or project.credential_id
        credential = db.get(RepositoryCredential, credential_id) if credential_id else None
        if credential is None or credential.host != "github.com":
            raise HTTPException(status_code=422, detail="Choose a stored GitHub credential (a token with contents and "
                                                        "pull-request write access) for this repository")
    elif target != "simulation":
        raise HTTPException(status_code=422, detail="target must be simulation or github")
    run = WorkflowRun(project_id=project.id, workflow_type="release", status="queued", current_step="devops_engineer",
                      state_snapshot={"sprint": sprint.key, "actor": actor})
    db.add(run)
    db.flush()
    release = Release(project_id=project.id, sprint_id=sprint.id, workflow_run_id=run.id, status="preparing",
                      mode=target, repository=repository, credential_id=credential_id if target == "github" else None,
                      base_branch=base_branch or None, head_branch=f"ai-team/{sprint.key.lower()}",
                      create_issues=create_issues and target == "github", issues=[], task_keys=[t.key for t in done],
                      devops={}, local_checks=[], secret_findings=[], ci_checks=[], created_by=actor)
    db.add(release)
    db.flush()
    record_audit(db, actor=actor, action="release.prepare", entity_type="release", entity_id=release.id,
                 project_id=project.id, after={"sprint": sprint.key, "mode": target, "repository": repository})
    db.commit()
    _pool.submit(run_prepare, release.id)
    return release


def _test_commands(db: Session, tasks: list[Task]) -> list[list[str]]:
    commands = []
    for task in tasks:
        change = db.scalar(select(TaskExecution).where(TaskExecution.task_id == task.id, TaskExecution.status == "succeeded")
                           .order_by(TaskExecution.created_at.desc()))
        qa = db.scalar(select(TestRun).where(TestRun.task_id == task.id, TestRun.status == "passed")
                       .order_by(TestRun.created_at.desc()))
        for item in (change, qa):
            if item and item.test_command and item.test_command not in commands:
                commands.append(item.test_command)
    return commands


def _notes(db: Session, release: Release, sprint: Sprint, tasks: list[Task], project: Project) -> str:
    stories = {t.story_id for t in tasks}
    done_stories = db.scalars(select(UserStory).where(UserStory.id.in_(stories), UserStory.status == "done")).all()
    bugs = db.scalars(select(Bug).where(Bug.task_id.in_([t.id for t in tasks]))).all()
    lines = [f"# {sprint.key}: {sprint.name}", "", f"**Goal:** {sprint.goal}", "",
             f"Prepared by AI Software Team for project *{project.name}*. Every task below passed code review, security "
             "review and the Tester's independent tests.", "", "## Tasks", ""]
    for task in tasks:
        change = db.scalar(select(TaskExecution).where(TaskExecution.task_id == task.id, TaskExecution.commit_sha.is_not(None))
                           .order_by(TaskExecution.created_at.desc()))
        lines.append(f"- **{task.key}** {task.title} ({task.type}, story {task.story.key})"
                     + (f" — `{change.commit_sha[:10]}` by {change.agent_key}" if change else ""))
    if done_stories:
        lines += ["", "## Stories completed", ""] + [f"- **{s.key}** {s.title}" for s in done_stories]
    if bugs:
        lines += ["", "## Bugs found and fixed during the sprint", ""] + [
            f"- **{b.key}** [{b.severity}] {b.title} — {b.status}" for b in bugs]
    lines += ["", "## Checks before release", ""] + [
        f"- `{' '.join(c['argv'])}`: {'passed' if c['exit_code'] == 0 else 'FAILED'}" for c in release.local_checks]
    if release.devops.get("files"):
        lines += ["", "## Container and CI (DevOps Engineer)", "", release.devops.get("summary", ""), ""] + [
            f"- `{f}`" for f in release.devops["files"]]
    if release.issues:
        lines += ["", "## Issues", ""] + [f"- Closes #{i['number']} ({i['title']})" for i in release.issues]
    return "\n".join(lines) + "\n"


def run_prepare(release_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        release = db.get(Release, release_id)
        run = db.get(WorkflowRun, release.workflow_run_id)
        sprint = db.get(Sprint, release.sprint_id)
        project = db.get(Project, release.project_id)
        run.status = "running"
        db.commit()
        try:
            ws = _sprint_workspace(project.id, sprint)
            repo, base = repos.ensure_repository(project)
            tasks = _done_tasks(db, sprint)
            commands = _test_commands(db, tasks)
            context = (language_line(project.language) + f"# Release {sprint.key} of {project.name}\n\n"
                       + "# Repository files\n```\n" + "\n".join(ws.list_files(1000)) + "\n```\n\n"
                       + "# Test commands\n" + "\n".join(f"- {' '.join(c)}" for c in commands) + "\n")
            for name in ("Dockerfile", ".github/workflows/ci.yml"):
                try:
                    context += f"\n# Existing {name}\n```\n{ws.read_file(name)}\n```\n"
                except (policy.PolicyError, OSError):
                    pass
            output, _ = run_agent(db, DEVOPS_ENGINEER, project_id=project.id, workflow_run_id=run.id,
                                  user_message=context, validate=check_devops)
            problems = check_devops(output)
            if problems:
                raise AgentFailed("devops_engineer", "; ".join(problems))
            for change in output.files:
                ws.write_file(change.path, change.content)
            ws.commit(f"{sprint.key}: container and CI by the DevOps Engineer")
            release.devops = {"summary": output.summary, "files": [f.path for f in output.files], "notes": output.notes}
            runner = sandbox.current()
            release.local_checks = [{"argv": c, "exit_code": r.exit_code, "output": policy.tail(r.output, 4000),
                                     "duration_ms": r.duration_ms}
                                    for c in commands for r in [runner.run(ws, c)]]
            if release.mode == "simulation":
                release.base_branch = base
            _, diff = ws.diff(base)  # everything the sprint adds to the baseline
            release.secret_findings = scan_secrets(diff)
            release.notes_md = _notes(db, release, sprint, tasks, project)
            failed = [c for c in release.local_checks if c["exit_code"] != 0]
            if failed or release.secret_findings:
                release.status = "checks_failed"
                release.error = ("Tests fail on the sprint branch: " + ", ".join(" ".join(c["argv"]) for c in failed)
                                 if failed else "Possible secrets in the change: " + "; ".join(release.secret_findings))
                run.status = "failed"
            else:
                release.status = "awaiting_approval"
                run.status = "awaiting_approval"
                db.add(Approval(project_id=project.id, workflow_run_id=run.id, approval_type="RELEASE", status="pending",
                                requested_by="devops_engineer",
                                requested_data={"release_id": str(release.id), "sprint": sprint.key, "mode": release.mode,
                                                "repository": release.repository, "tasks": release.task_keys}))
            run.current_step = "approval"
            db.commit()
        except (AgentFailed, repos.RepoError, policy.PolicyError, RuntimeError, OSError, HTTPException) as exc:
            db.rollback()
            _fail(db, release_id, getattr(exc, "detail", None) or str(exc))


def _fail(db: Session, release_id: uuid.UUID, message: str) -> None:
    release = db.get(Release, release_id)
    release.status, release.error = "failed", str(message)[:2000]
    run = db.get(WorkflowRun, release.workflow_run_id)
    if run:
        run.status = "failed"
    db.commit()


def _remote(db: Session, release: Release):
    project = db.get(Project, release.project_id)
    repo, base = repos.ensure_repository(project)
    if release.mode == "simulation":
        return repo, github.LocalRemote(repo, base, ci_passed=all(c["exit_code"] == 0 for c in release.local_checks))
    from app.services.credentials import decrypt_token
    credential = db.get(RepositoryCredential, release.credential_id) if release.credential_id else None
    if credential is None:
        raise github.GitHubError("The GitHub credential of this release was deleted")
    token = decrypt_token(credential.token_encrypted)
    credential.last_used_at = datetime.now(timezone.utc)
    if github._override:
        return repo, github._override(release, token)
    return repo, github.GitHubRemote(release.repository, token)


def decide(db: Session, approval: Approval, decision: str, comment: str | None, actor: str) -> Release:
    release = db.get(Release, uuid.UUID(approval.requested_data["release_id"]))
    if approval.status != "pending":
        raise HTTPException(status_code=409, detail="This approval was already decided")
    if decision not in ("approve", "reject"):
        raise HTTPException(status_code=422, detail="Approve or reject a release; to change it, fix the tasks and prepare again")
    approval.status = "approved" if decision == "approve" else "rejected"
    approval.decision, approval.decided_by, approval.decided_at = comment, actor, datetime.now(timezone.utc)
    record_audit(db, actor=actor, action=f"release.{approval.approval_type.lower()}.{approval.status}", entity_type="release",
                 entity_id=release.id, project_id=release.project_id, after={"comment": comment})
    if approval.approval_type == "RELEASE":
        release.status = "publishing" if decision == "approve" else "rejected"
        db.commit()
        if decision == "approve":
            _pool.submit(publish, release.id)
    else:  # MERGE
        release.status = "merging" if decision == "approve" else "merge_rejected"
        db.commit()
        if decision == "approve":
            _pool.submit(merge, release.id, actor)
    return release


def publish(release_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        release = db.get(Release, release_id)
        sprint = db.get(Sprint, release.sprint_id)
        try:
            repo, remote = _remote(db, release)
            if not release.base_branch:
                release.base_branch = remote.default_branch()
            release.head_sha = remote.push(repo, f"sprint/{sprint.key}", release.head_branch, release.base_branch)
            if release.create_issues and not release.issues:
                tasks = db.scalars(select(Task).where(Task.project_id == release.project_id,
                                                      Task.key.in_(release.task_keys))).all()
                for story in {t.story for t in tasks}:
                    issue = remote.create_issue(f"{story.key}: {story.title}",
                                                f"As {story.as_a}, I want {story.i_want}, so that {story.so_that}.")
                    release.issues = [*release.issues, {**issue, "title": story.title}]
                project = db.get(Project, release.project_id)
                release.notes_md = _notes(db, release, sprint, _done_tasks(db, sprint), project)
            pull = remote.open_pull(release.head_branch, release.base_branch,
                                    f"{sprint.key}: {sprint.goal or sprint.name}"[:250], release.notes_md)
            release.pr_number, release.pr_url = pull["number"], pull["url"]
            release.status = "checks_pending"
            record_audit(db, actor="devops_engineer", action="release.pull_request", entity_type="release",
                         entity_id=release.id, project_id=release.project_id,
                         after={"pr": release.pr_url, "head": release.head_branch, "sha": release.head_sha})
            db.commit()
        except (github.GitHubError, repos.RepoError, OSError, HTTPException) as exc:
            db.rollback()
            _fail(db, release_id, getattr(exc, "detail", None) or str(exc))
            return
    refresh_checks_by_id(release_id)
    if settings.release_poll_seconds and release.mode == "github":
        threading.Thread(target=_watch, args=(release_id,), daemon=True, name="release-watch").start()


def _watch(release_id: uuid.UUID) -> None:
    deadline = time.monotonic() + settings.release_poll_minutes * 60
    while time.monotonic() < deadline:
        time.sleep(settings.release_poll_seconds)
        with SessionLocal() as db:
            if db.get(Release, release_id).status not in ("checks_pending",):
                return
        refresh_checks_by_id(release_id)


def refresh_checks_by_id(release_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        try:
            refresh_checks(db, db.get(Release, release_id))
        except (github.GitHubError, HTTPException) as exc:
            log.warning("Checks of release %s: %s", release_id, getattr(exc, "detail", exc))


def refresh_checks(db: Session, release: Release) -> Release:
    if release.status not in ("checks_pending", "ci_failed"):
        raise HTTPException(status_code=409, detail=f"The release is {release.status}; checks are read while the pull "
                                                    "request waits for them")
    try:
        _, remote = _remote(db, release)
        checks = remote.checks(release.head_sha)
    except github.GitHubError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    release.ci_checks = checks
    finished = checks and all(c["status"] == "completed" for c in checks)
    failed = [c for c in checks if c["status"] == "completed" and c["conclusion"] not in ("success", "neutral", "skipped")]
    if failed:
        release.status = "ci_failed"
    elif finished:
        release.status = "awaiting_merge"
        if not db.scalar(select(Approval.id).where(Approval.workflow_run_id == release.workflow_run_id,
                                                   Approval.approval_type == "MERGE", Approval.status == "pending")):
            db.add(Approval(project_id=release.project_id, workflow_run_id=release.workflow_run_id, approval_type="MERGE",
                            status="pending", requested_by="devops_engineer",
                            requested_data={"release_id": str(release.id), "pr": release.pr_url,
                                            "checks": [c["name"] for c in checks]}))
    else:
        release.status = "checks_pending"
    db.commit()
    return release


def merge(release_id: uuid.UUID, actor: str) -> None:
    with SessionLocal() as db:
        release = db.get(Release, release_id)
        sprint = db.get(Sprint, release.sprint_id)
        try:
            _, remote = _remote(db, release)
            checks = remote.checks(release.head_sha)  # green at the moment of merging, not only when approved
            if not checks or any(c["status"] != "completed" or c["conclusion"] not in ("success", "neutral", "skipped")
                                 for c in checks):
                release.ci_checks, release.status = checks, "ci_failed"
                release.error = "The checks are no longer green; nothing was merged"
                db.commit()
                return
            release.merge_sha = remote.merge(release.pr_number, release.head_sha, f"Merge {sprint.key} ({release.head_branch})")
            release.status, release.error = "merged", None
            run = db.get(WorkflowRun, release.workflow_run_id)
            run.status, run.current_step = "succeeded", "done"
            record_audit(db, actor=actor, action="release.merged", entity_type="release", entity_id=release.id,
                         project_id=release.project_id, after={"merge_sha": release.merge_sha, "pr": release.pr_url})
            db.commit()
        except (github.GitHubError, repos.RepoError, OSError, HTTPException) as exc:
            db.rollback()
            _fail(db, release_id, getattr(exc, "detail", None) or str(exc))


def summary(db: Session, release: Release) -> dict:
    sprint = db.get(Sprint, release.sprint_id)
    approvals = db.scalars(select(Approval).where(Approval.workflow_run_id == release.workflow_run_id,
                                                  Approval.status == "pending")).all() if release.workflow_run_id else []
    from app.models.agent import AgentRun
    from app.services import provenance
    agent_run = db.scalar(select(AgentRun.id).where(AgentRun.workflow_run_id == release.workflow_run_id)
                          .order_by(AgentRun.created_at.desc())) if release.workflow_run_id else None
    return {"id": release.id, "sprint": sprint.key, "sprint_id": sprint.id, "status": release.status, "mode": release.mode,
            "repository": release.repository, "base_branch": release.base_branch, "head_branch": release.head_branch,
            "head_sha": release.head_sha, "merge_sha": release.merge_sha, "pr_number": release.pr_number,
            "pr_url": release.pr_url, "issues": release.issues, "tasks": release.task_keys, "devops": release.devops,
            "local_checks": release.local_checks, "secret_findings": release.secret_findings,
            "ci_checks": release.ci_checks, "notes_md": release.notes_md, "error": release.error,
            "created_by": release.created_by, "created_at": release.created_at, "updated_at": release.updated_at,
            "pending_approval": ({"id": approvals[0].id, "type": approvals[0].approval_type} if approvals else None),
            "produced_by": provenance.lookup(db, [agent_run]).get(agent_run) if agent_run else None}


def recover_interrupted() -> int:
    with SessionLocal() as db:
        items = db.scalars(select(Release).where(Release.status.in_(("preparing", "publishing", "merging")))).all()
        for release in items:
            release.status, release.error = "failed", "Interrupted by a server restart; prepare the release again"
        db.commit()
        return len(items)
