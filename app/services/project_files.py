"""Project files: a readable copy of each project's analyses in a folder on the host.

The database stays the source of truth; this folder is a mirror you can open in a file manager or editor. After every
idea or requirement analysis (and every decision) the platform rewrites the project's folder:

    <PROJECT_FILES_DIR>/<project-name>-<id8>/
        README.md                       what is where (this index)
        project.json                    name, idea, brief, links, statuses
        idea-analysis/01_2026-12-20_11-01/
            run.json                    status, models, reused steps, owner feedback, answers, decision
            1_idea_analyst/input.md     what the agent was given (system prompt and context)
            1_idea_analyst/output.json  what it returned
            1_idea_analyst/execution.json  where it ran: process or terminal command, folder, host, tokens, time
            report.md                   the report shown in the UI
        requirements/R-1/01_.../        the same for each requirement analysis
        tasks/T-1/01_.../               development runs: summary, diff, test output, sandbox commands
"""
import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.agent import AgentRun, AgentRunAttempt
from app.models.backlog import Report, Task, TaskExecution
from app.models.project import Project, ProjectAsset, Requirement
from app.models.workflow import Approval, WorkflowRun

logger = logging.getLogger(__name__)
MAX_TREE = 400
_inflight = 0
_inflight_lock = threading.Lock()


def root() -> Path:
    return Path(settings.project_files_dir)


def enabled() -> bool:
    return bool(settings.project_files_dir) and root().is_dir() and os.access(root(), os.W_OK)


def host_path(path: Path | None = None) -> str | None:
    """The same path as seen on the host (the folder is a bind mount); None when it is not configured."""
    base = settings.project_files_host_path.rstrip("/")
    if not base:
        return None
    if path is None:
        return base
    return base + "/" + str(path.relative_to(root())) if path != root() else base


def _slug(name: str) -> str:
    return re.sub(r"[^\w-]+", "-", name, flags=re.UNICODE).strip("-")[:60] or "project"


def project_dir(project: Project) -> Path:
    """The folder is the project's machine name; an older folder of the same project is renamed in place."""
    wanted = root() / project.machine_name
    if not wanted.exists():
        for existing in root().iterdir():
            marker = existing / ".project-id"
            old_style = existing.name.endswith(f"-{str(project.id)[:8]}")
            if existing.is_dir() and (old_style or (marker.is_file() and marker.read_text().strip() == str(project.id))):
                existing.rename(wanted)
                break
    from app.services import project_docs
    project_docs.ensure_layout(wanted)
    return wanted


def open_permissions() -> int:
    """Files written before the project folders were kept writable for you (Git's files were the API user's only):
    every file readable and writable by you, so you and Claude Code can work in source/."""
    if not enabled():
        return 0
    count = 0
    for path in root().rglob("*"):
        try:
            if path.is_symlink():
                continue
            mode = path.stat().st_mode & 0o777
            wanted = 0o777 if path.is_dir() or mode & 0o100 else 0o666
            if mode != wanted:
                os.chmod(path, wanted)
                count += 1
        except OSError:
            continue
    return count


# --- writing -------------------------------------------------------------------------------------------------

def _mkdir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    for part in [path, *path.parents]:
        if part == root() or root() not in part.parents:
            break
        try:
            os.chmod(part, 0o777)  # the API runs as another user than you; keep the folder yours to manage
        except PermissionError:
            pass


def _write(path: Path, content: str) -> None:
    _mkdir(path.parent)
    if path.exists() and path.read_text(encoding="utf-8", errors="replace") == content:
        return
    path.write_text(content, encoding="utf-8")
    try:
        os.chmod(path, 0o666)
    except PermissionError:
        pass


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n"


def _stamp(value: datetime) -> str:
    return value.strftime("%Y-%m-%d_%H-%M")


def _agent_dirs(db: Session, run: WorkflowRun, folder: Path, order: list[str]) -> None:
    agent_runs = db.scalars(select(AgentRun).where(AgentRun.workflow_run_id == run.id).order_by(AgentRun.created_at)).all()
    for agent_run in agent_runs:
        position = order.index(agent_run.agent_key) + 1 if agent_run.agent_key in order else 0
        target = folder / f"{position}_{agent_run.agent_key}"
        attempts = db.scalars(select(AgentRunAttempt).where(AgentRunAttempt.agent_run_id == agent_run.id)
                              .order_by(AgentRunAttempt.attempt)).all()
        last = attempts[-1] if attempts else None
        if last is not None:
            _write(target / "input.md", f"# {agent_run.agent_key}: what the agent was given\n\n"
                   f"## System prompt (instructions and skills)\n\n{last.system_prompt}\n\n"
                   f"## Context (user message, attempt {last.attempt})\n\n{last.user_message}\n")
        output = (agent_run.output_payload or {}).get("output")
        if output is not None:
            _write(target / "output.json", _json(output))
        elif last is not None and last.raw_output:
            _write(target / "output.txt", last.raw_output)
        _write(target / "execution.json", _json({
            "agent": agent_run.agent_key, "status": agent_run.status, "provider": agent_run.model_provider,
            "model": agent_run.model_name, "skills": agent_run.skills, "started_at": agent_run.started_at,
            "finished_at": agent_run.finished_at, "input_tokens": agent_run.input_tokens,
            "output_tokens": agent_run.output_tokens, "error": agent_run.error_message,
            "attempts": [{"attempt": a.attempt, "provider": a.provider, "model": a.model, "effort": a.effort,
                          "duration_ms": a.duration_ms, "input_tokens": a.input_tokens, "output_tokens": a.output_tokens,
                          "problems": a.problems, "error": a.error, "ran_at": a.execution or {"where": "not recorded "
                          "(this attempt ran before execution details were kept)"}} for a in attempts]}))


def _run_dir(db: Session, run: WorkflowRun, folder: Path, order: list[str]) -> None:
    approval = db.scalar(select(Approval).where(Approval.workflow_run_id == run.id))
    state = run.state_snapshot or {}
    _write(folder / "run.json", _json({
        "workflow_run_id": run.id, "type": run.workflow_type, "status": run.status, "created_at": run.created_at,
        "current_step": run.current_step, "error": state.get("error"), "models": state.get("models"),
        "from_step": state.get("from_step"), "reused_outputs_from_runs": state.get("reused") or {},
        "improvement_round": state.get("improvement", False), "owner_feedback": state.get("feedback"),
        "owner_answers": state.get("answers") or [], "warnings": state.get("warnings") or {},
        "decision": {"status": approval.status, "by": approval.decided_by, "at": approval.decided_at,
                     "comment": approval.decision} if approval else None}))
    _agent_dirs(db, run, folder, order)
    from app.services import console
    log = console.as_text(db, run.id)
    if log:
        _write(folder / "console.log", log)
    report = db.scalar(select(Report).where(Report.workflow_run_id == run.id).order_by(Report.created_at.desc()))
    if report is not None:
        _write(folder / "report.md", report.content_markdown)


def sync(db: Session, project: Project) -> Path | None:
    """Rewrite the project's folder from the database. Returns the folder, or None when the feature is off."""
    if not enabled():
        return None
    from app.agents.inception_specs import INCEPTION_PIPELINE
    from app.agents.specs import PIPELINE

    base = project_dir(project)
    _write(base / ".project-id", f"{project.id}\n")
    _write(base / "project.json", _json({
        "id": project.id, "name": project.name, "name_en": project.name_en, "machine_name": project.machine_name, "description": project.description, "language": project.language,
        "brief": project.brief, "links": project.links, "inception_status": project.inception_status,
        "source": project.source_type, "repository_url": project.repository_url}))
    runs = db.scalars(select(WorkflowRun).where(WorkflowRun.project_id == project.id).order_by(WorkflowRun.created_at)).all()
    runs_dir = base / "analysis" / "runs"
    idea_order = [s.key for s in INCEPTION_PIPELINE]
    for n, run in enumerate([r for r in runs if r.workflow_type == "project_inception"], 1):
        _run_dir(db, run, runs_dir / "idea-analysis" / f"{n:02d}_{_stamp(run.created_at)}", idea_order)
    from app.agents.plan_specs import PLAN_PIPELINE
    for n, run in enumerate([r for r in runs if r.workflow_type == "delivery_planning"], 1):
        _run_dir(db, run, runs_dir / "delivery-plans" / f"{n:02d}_{_stamp(run.created_at)}", [s.key for s in PLAN_PIPELINE])
    requirements = {str(r.id): r.key for r in db.scalars(select(Requirement).where(Requirement.project_id == project.id))}
    counters: dict[str, int] = {}
    for run in [r for r in runs if r.workflow_type == "requirement_analysis"]:
        key = requirements.get(run.state_snapshot.get("requirement_id"), "unknown")
        counters[key] = counters.get(key, 0) + 1
        _run_dir(db, run, runs_dir / "requirements" / key / f"{counters[key]:02d}_{_stamp(run.created_at)}",
                 [s.key for s in PIPELINE])
    tasks = {t.id: t.key for t in db.scalars(select(Task).where(Task.project_id == project.id))}
    counters = {}
    for ex in db.scalars(select(TaskExecution).where(TaskExecution.project_id == project.id)
                         .order_by(TaskExecution.created_at)).all():
        key = tasks.get(ex.task_id, "unknown")
        counters[key] = counters.get(key, 0) + 1
        folder = runs_dir / "tasks" / key / f"{counters[key]:02d}_{_stamp(ex.created_at)}"
        _write(folder / "summary.json", _json({
            "agent": ex.agent_key, "status": ex.status, "sandbox": ex.backend, "branch": ex.branch,
            "base_commit": ex.base_commit, "commit": ex.commit_sha, "changed_files": ex.changed_files,
            "tests_passed": ex.tests_passed, "test_command": ex.test_command, "summary": ex.summary,
            "known_issues": ex.known_issues, "error": ex.error, "started_by": ex.started_by,
            "branch_in_source": f"feature/{key}"}))
        _write(folder / "commands.json", _json(ex.command_log))
        if ex.workflow_run_id:
            from app.services import console
            log = console.as_text(db, ex.workflow_run_id)
            if log:
                _write(folder / "console.log", log)
        if ex.diff:
            _write(folder / "diff.patch", ex.diff)
        if ex.test_output:
            _write(folder / "test-output.txt", ex.test_output)
    from app.services import project_docs
    project_docs.write(db, project, base, _write)
    _write(base / "README.md", _readme(db, project, base))
    return base


def refresh_shared(db: Session, project: Project) -> bool:
    """Rewrite the project's shared context (CLAUDE.md, docs/, .agent/, the backlog in analysis/) from the database,
    without the run logs: called right before an agent reads it, so it sees the latest knowledge, hand-offs and
    backlog. False when the feature is off or the folder could not be written (the agent still gets its brief)."""
    if not enabled():
        return False
    try:
        base = project_dir(project)
        from app.services import project_docs
        project_docs.write(db, project, base, _write)
        _write(base / "README.md", _readme(db, project, base))
        return True
    except Exception:  # noqa: BLE001  (a problem with the folder never stops an agent)
        logger.exception("The shared context of %s was not refreshed", project.id)
        return False


def sync_quietly(project_id: uuid.UUID) -> None:
    """Sync in its own session; a problem with the folder never breaks a workflow."""
    global _inflight
    if not enabled():
        return
    with _inflight_lock:
        _inflight += 1
    try:
        with SessionLocal() as db:
            project = db.get(Project, project_id)
            if project is not None:
                sync(db, project)
    except Exception:  # noqa: BLE001
        logger.exception("Could not write the project files of %s", project_id)
    finally:
        with _inflight_lock:
            _inflight -= 1


def wait_idle(timeout: float = 10.0) -> None:
    from app.services import project_docs
    project_docs.cancel_pending()
    deadline = time.monotonic() + timeout
    while _inflight and time.monotonic() < deadline:
        time.sleep(0.02)


# --- where things are -----------------------------------------------------------------------------------------

def locations(db: Session, project: Project) -> dict:
    """Where this project's inputs, outputs and runs live: the project folder, the database, and the workspace."""
    pid = project.id
    ws = Path(settings.workspace_root)
    folder = project_dir(project) if enabled() else None

    def place(path: Path, what: str) -> dict:
        return {"what": what, "container_path": str(path), "exists": path.exists(),
                "volume": settings.workspace_volume, "host_path": f"{settings.workspace_volume_path}/{path.relative_to(ws)}"
                if settings.workspace_volume_path else None}

    count = lambda model, *where: db.scalar(select(func.count()).select_from(model).where(*where))  # noqa: E731
    run_ids = select(WorkflowRun.id).where(WorkflowRun.project_id == pid)
    agent_run_ids = select(AgentRun.id).where(AgentRun.project_id == pid)
    return {
        "project_files": {
            "enabled": folder is not None, "container_path": str(folder) if folder else settings.project_files_dir,
            "host_path": host_path(folder) if folder else settings.project_files_host_path or None,
            "note": "A readable copy of every analysis, rewritten after each run and decision. The database stays "
                    "the source of truth." if folder else
                    "Not set up: mount a host folder at PROJECT_FILES_DIR (see README, 'Project files').",
            "tree": tree(folder) if folder else []},
        "inputs": [
            {"what": "Idea and brief (the form)", "stored_in": "database: projects.description, projects.brief, projects.links"},
            {"what": "Images attached to the brief", "stored_in": "files",
             **place(ws / ".project-assets" / str(pid), "Images"),
             "count": count(ProjectAsset, ProjectAsset.project_id == pid)},
            {"what": "Imported code (Git or archive)", "stored_in": "files", **place(ws / str(pid), "Imported code")},
            {"what": "Context each agent received", "stored_in": "database: agent_run_attempts.system_prompt, user_message",
             "count": count(AgentRunAttempt, AgentRunAttempt.agent_run_id.in_(agent_run_ids))}],
        "outputs": [
            {"what": "Agent outputs (JSON)", "stored_in": "database: agent_runs.output_payload, workflow_runs.state_snapshot",
             "count": count(AgentRun, AgentRun.project_id == pid)},
            {"what": "Reports (Markdown)", "stored_in": "database: reports", "count": count(Report, Report.project_id == pid)},
            {"what": "Decisions and answers", "stored_in": "database: approvals, workflow_runs.state_snapshot.answers",
             "count": count(Approval, Approval.workflow_run_id.in_(run_ids))},
            {"what": "Requirements created", "stored_in": "database: requirements",
             "count": count(Requirement, Requirement.project_id == pid)},
            {"what": "Development repository and task worktrees", "stored_in": "files",
             **place(ws / ".dev" / str(pid), "Git repository: repo/, sprints/SP-n, tasks/T-n")},
            {"what": "Documents (deliverables)", "stored_in": "files", **place(ws / ".deliverables" / str(pid), "Deliverables")}],
        "database": {"engine": "PostgreSQL 16", "container": "ai-team-db", "volume": settings.database_volume,
                     "database": settings.database_url.rsplit("/", 1)[-1]},
        "runs": _runs(db, project)}


def _runs(db: Session, project: Project) -> list[dict]:
    runs = {r.id: r for r in db.scalars(select(WorkflowRun).where(WorkflowRun.project_id == project.id))}
    requirements = {str(r.id): r.key for r in db.scalars(select(Requirement).where(Requirement.project_id == project.id))}
    rows = []
    agent_runs = db.scalars(select(AgentRun).where(AgentRun.project_id == project.id)
                            .order_by(AgentRun.created_at.desc()).limit(60)).all()
    for agent_run in agent_runs:
        last = db.scalar(select(AgentRunAttempt).where(AgentRunAttempt.agent_run_id == agent_run.id)
                         .order_by(AgentRunAttempt.attempt.desc()))
        run = runs.get(agent_run.workflow_run_id)
        subject = "idea" if run and run.workflow_type == "project_inception" else \
            requirements.get((run.state_snapshot or {}).get("requirement_id"), run.workflow_type if run else "") if run else ""
        rows.append({"agent_run_id": agent_run.id, "agent_key": agent_run.agent_key, "subject": subject,
                     "workflow": run.workflow_type if run else None, "status": agent_run.status,
                     "provider": agent_run.model_provider, "model": agent_run.model_name,
                     "started_at": agent_run.started_at, "attempts": agent_run.attempts,
                     "execution": (last.execution if last else None) or {"where": "not recorded (ran before execution "
                                                                              "details were kept)"}})
    return rows


def tree(folder: Path) -> list[dict]:
    if not folder.is_dir():
        return []
    entries = []
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            entries.append({"path": str(path.relative_to(folder)), "size": path.stat().st_size})
            if len(entries) >= MAX_TREE:
                break
    return entries


def read(project: Project, relative: str) -> str:
    """One file of the project's folder, for the UI (text only, inside the folder)."""
    base = project_dir(project).resolve()
    target = (base / relative).resolve()
    if base not in target.parents or not target.is_file():
        raise FileNotFoundError(relative)
    return target.read_text(encoding="utf-8", errors="replace")[:500_000]


def _readme(db: Session, project: Project, base: Path) -> str:
    from app.services import code_parts
    parts = code_parts.parts(project)
    several = len(parts) > 1
    lines = [f"# {project.name}: project folder", "",
             "Written by AI Software Team. Open this folder in your IDE (or `claude` in it): `CLAUDE.md` / `AGENTS.md`",
             "tell Claude Code, Cursor and other agent tools what the project is and where everything is.", "",
             f"- This folder on your machine: `{host_path(base) or base}`",
             f"- Inside the API container: `{base}`", "",
             "## Folders", "",
             "| Folder | What is in it |", "|---|---|",
             "| `CLAUDE.md`, `AGENTS.md`, `.cursor/rules/` | The project, where things are, its knowledge, the Git workflow, "
             "the open tasks (the same text for every tool) |",
             "| `docs/requirements.md`, `architecture.md`, `database-schema.md`, `coding-standards.md` | The requirements "
             "and the project knowledge (" + ("the whole project's; each sub-project has its own" if several else
                                              "kept by the platform, followed by every agent") + ") |",
             *(["| `docs/contracts.md` | What the sub-projects offer each other |"] if several else []),
             "| `.agent/` | `project-context.md`, `decisions.md`, `pitfalls.md`, `current-sprint.md`"
             + ("" if several else ", `task-handoffs/T-n.md` (what each done task left)") + " |",
             "| `analysis/BACKLOG.md`, `requirements/`, `epics/`, `stories/`, `tasks/`, `sprints/` | One Markdown file per "
             "item, with its status |",
             "| `analysis/runs/` | Every agent run: what each agent was given, what it returned, where it ran |",
             "| `docs/HOW-TO-RUN.md`, `docs/releases/`, `docs/tasks/` | How to run; what was delivered |",
             *([f"| `{p['folder']}/` | Sub-project **{p['name']}**{': ' + p['description'] if p['description'] else ''}: "
                "`source/` (its Git repository), its own `docs/`, `.agent/`, `CLAUDE.md`, `AGENTS.md` |" for p in parts]
               if several else
               ["| `source/` | The code: its Git repository (develop, main, feature/T-n, sprint/SP-n, tags vN) |"]),
             "| `releases/vN/` | The files of each version (and the built app, e.g. the APK) |",
             "| `project.json` | The idea, brief, links and statuses |", "",
             "Everything except the code is rewritten from the platform's database; edit the knowledge in the platform "
             "(Code & run → Project knowledge). A project starts with one sub-project (its code in `source/`); when it "
             "gets a second, each sub-project gets its own folder.", ""]
    return "\n".join(lines)
