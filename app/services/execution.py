"""Developer agents at work: one execution = one agent implementing one task in its worktree.

    Ready task in the active sprint
      -> in_progress (assigned to backend_developer / frontend_developer)
      -> agent writes files -> tests run in the sandbox -> failing output goes back to the agent (DEV_MAX_ATTEMPTS)
      -> passing: commit on task/T-n, task to code_review with the change as evidence
      -> still failing or an error: task to human_review with the reason
    When the task later reaches done, its branch is merged into sprint/SP-n (integrate()).
"""
import logging
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.dev_specs import DEV_AGENT_SPECS, DEV_AGENTS, DevAgentSpec, DevOutput, check_dev_output
from app.agents.runner import AgentFailed, run_agent
from app.core.config import settings
from app.db.session import SessionLocal
from app.execution import mock_server, policy, repo as repos, sandbox, test_results
from app.i18n import language_line
from app.llm.base import LLMError
from app.llm.catalog import ModelChoice, ModelSelection
from app.llm.router import provider_for
from app.models.backlog import Sprint, Task, TaskDependency, TaskEvent, TaskExecution
from app.models.deliverable import Deliverable
from app.models.project import Project
from app.models.workflow import WorkflowRun
from app.services import code_parts, stacks, task_flow, testing_level
from app.services.audit import record_audit
from app.services.reports import build_task_brief

log = logging.getLogger(__name__)
WORKFLOW_TYPE = "task_execution"
RUNNABLE = {"ready", "in_progress", "bug_reported"}
SIMULATED_PROVIDERS = {"simulation", "fake"}
MAX_CONTEXT_FILE_CHARS = 60_000
_executor = ThreadPoolExecutor(max_workers=settings.execution_max_concurrent, thread_name_prefix="dev-agent")


DEV_BY_KEY = {s.key: s for s in DEV_AGENT_SPECS}


def agent_for(task: Task, fallback: bool = False) -> DevAgentSpec | None:
    """The developer agent of a task: the one the owner assigned, else the one for its type. `fallback`: a task type
    without its own agent (testing, ...) goes to the Backend Developer (a sprint run does this)."""
    chosen = (task.agent_choice or {}).get("agent")
    if chosen in DEV_BY_KEY:
        return DEV_BY_KEY[chosen]
    spec = DEV_AGENTS.get(task.type)
    return spec or (DEV_BY_KEY["backend_developer"] if fallback else None)


def sprint_models(db: Session, task: Task) -> ModelSelection | None:
    """The models chosen for the task's sprint (when it ran with the agents), for every agent on its tasks."""
    sprint = db.get(Sprint, task.sprint_id) if task.sprint_id else None
    if sprint is None or not sprint.models:
        return None
    return ModelSelection.model_validate(sprint.models)


def choice_for(db: Session, task: Task, agent_key: str):
    """The model an agent uses on a task: the task's own (its card), else the sprint's, else the default (None)."""
    c = task.agent_choice or {}
    spec = agent_for(task, fallback=True)
    if c.get("provider") and c.get("model") and spec is not None and spec.key == agent_key:
        return ModelChoice(provider=c["provider"], model=c["model"], effort=c.get("effort") or None)
    models = sprint_models(db, task)
    return models.choice_for(agent_key) if models else None


def task_models(task: Task, models: ModelSelection | None) -> ModelSelection:
    """The run's models, with the task's own model (chosen on its card) for its agent."""
    merged = ModelSelection.model_validate((models or ModelSelection()).model_dump())
    choice = task.agent_choice or {}
    spec = agent_for(task, fallback=True)
    if choice.get("provider") and choice.get("model") and spec is not None:
        merged.agents[spec.key] = ModelChoice(provider=choice["provider"], model=choice["model"],
                                              effort=choice.get("effort") or None)
    return merged


def _running(db: Session, task: Task) -> TaskExecution | None:
    return db.scalar(select(TaskExecution).where(TaskExecution.task_id == task.id,
                                                 TaskExecution.status.in_(("queued", "running"))))


def preflight(db: Session, task: Task, models: ModelSelection | None, fallback: bool = False) -> DevAgentSpec:
    """Why an agent cannot take this task now, as an HTTP error; else its spec."""
    spec = agent_for(task, fallback)
    if spec is None:
        raise HTTPException(status_code=422, detail=f"{task.key} is a {task.type} task; developer agents take backend, "
                                                    "frontend and UX tasks (testing tasks go to the QA agent in phase 6)")
    if task.status not in RUNNABLE:
        raise HTTPException(status_code=409, detail=f"{task.key} is {task.status}; an agent can take a task that is "
                                                    "ready, in progress or has a reported bug")
    sprint = db.get(Sprint, task.sprint_id) if task.sprint_id else None
    if sprint is None or sprint.status != "active":
        raise HTTPException(status_code=409, detail=f"{task.key} is not in the active sprint; start the sprint first")
    waiting = task_flow.blocked_by(db, task)
    if waiting:
        raise HTTPException(status_code=422, detail="Blocked by unfinished dependencies: " + ", ".join(t.key for t in waiting))
    if _running(db, task):
        raise HTTPException(status_code=409, detail=f"An agent is already working on {task.key}")
    if settings.execution_backend == "process":
        project = db.get(Project, task.project_id)
        if project.workspace_path:
            raise HTTPException(status_code=409, detail="This project has imported code, which runs only in the "
                                                        "Docker sandbox: set EXECUTION_BACKEND=docker (see README)")
        try:
            provider = provider_for(spec.key, models.choice_for(spec.key) if models else None)
        except LLMError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if provider.name not in SIMULATED_PROVIDERS:
            raise HTTPException(status_code=409, detail="Code written by a real model runs only in the Docker sandbox: "
                                                        "set EXECUTION_BACKEND=docker, or choose a simulated model")
    return spec


def start(db: Session, task: Task, actor: str, models: ModelSelection | None = None,
          fallback: bool = False, sprint_run_id: str | None = None) -> TaskExecution:
    from app.models.project import Project
    from app.services import first_version
    first_version.require(db.get(Project, task.project_id), "let the developer agents write code")
    models = task_models(task, models or sprint_models(db, task))
    spec = preflight(db, task, models, fallback)
    if task.status != "in_progress":
        task_flow.transition(db, task, task_flow.Move("in_progress", note=f"Taken by {spec.display_name}",
                                                      assignee=spec.key), actor)
    elif task.assignee != spec.key:
        task.assignee = spec.key
    run = WorkflowRun(project_id=task.project_id, workflow_type=WORKFLOW_TYPE, status="queued", current_step=spec.key,
                      state_snapshot={"task": task.key, "actor": actor, "sprint_run_id": sprint_run_id,
                                      "models": (models or ModelSelection()).model_dump(mode="json")})
    db.add(run)
    db.flush()
    execution = TaskExecution(project_id=task.project_id, task_id=task.id, workflow_run_id=run.id, agent_key=spec.key,
                              status="queued", backend=settings.execution_backend, branch=code_parts.code_for_task(db, task).task_branch(task.key),
                              started_by=actor, changed_files=[], diff="", test_command=[], test_output="",
                              attempts=0, command_log=[], summary="", known_issues=[])
    db.add(execution)
    db.flush()
    record_audit(db, actor=actor, action="task.agent_started", entity_type="task", entity_id=task.id,
                 project_id=task.project_id, after={"agent": spec.key, "execution_id": str(execution.id),
                                                    "backend": execution.backend})
    db.commit()
    _executor.submit(run_execution, execution.id)
    return execution


def start_sprint_agents(db: Session, sprint: Sprint, actor: str, models: ModelSelection | None = None) -> dict:
    """Give every ready, unblocked development task of the active sprint to its agent."""
    if sprint.status != "active":
        raise HTTPException(status_code=409, detail="Start the sprint first")
    started, skipped = [], []
    for task in db.scalars(select(Task).where(Task.sprint_id == sprint.id, Task.status == "ready").order_by(Task.position)):
        try:
            started.append({"task": task.key, "execution_id": start(db, task, actor, models).id})
        except HTTPException as exc:
            db.rollback()
            skipped.append({"task": task.key, "reason": exc.detail})
    started.sort(key=lambda x: int(x["task"].split("-")[1]))
    skipped.sort(key=lambda x: int(x["task"].split("-")[1]))
    return {"started": started, "skipped": skipped}


# --- the work itself ---------------------------------------------------------------------------

def _openapi_for(db: Session, task: Task) -> dict | None:
    from app.deliverables.service import storage_dir
    import json
    requirement_id = task.story.feature.requirement_id
    ready = db.scalar(select(Deliverable).where(Deliverable.requirement_id == requirement_id, Deliverable.type == "openapi",
                                                Deliverable.status == "ready").order_by(Deliverable.created_at.desc()))
    if ready is None:
        return None
    path = storage_dir(ready.id) / "openapi.json"
    return json.loads(path.read_text()) if path.exists() else None


def _review_notes(db: Session, task: Task) -> str:
    """The latest reason the task came back: review changes or a reported bug."""
    # (this sprint's round only: notes from an earlier sprint are about code that is gone)
    event = db.scalar(task_flow.this_cycle(select(TaskEvent).where(
        TaskEvent.task_id == task.id,
        TaskEvent.from_status.in_(("code_review", "bug_reported", "human_review", "testing", "ready_for_testing",
                                   "done")),
        TaskEvent.to_status.in_(("in_progress", "bug_reported"))), TaskEvent.created_at, db, task)
        .order_by(TaskEvent.created_at.desc()))
    bug = db.scalar(task_flow.this_cycle(select(TaskEvent).where(TaskEvent.task_id == task.id,
                                                                 TaskEvent.to_status == "bug_reported"),
                                         TaskEvent.created_at, db, task).order_by(TaskEvent.created_at.desc()))
    notes = [e.note for e in (bug, event) if e is not None and e.note]
    return "\n".join(dict.fromkeys(notes))


IMPORT_PATTERNS = (
    re.compile(r"""^\s*import\s+['"]package:[\w]+/([^'"]+)['"]""", re.M),        # Dart: package:<app>/x.dart -> lib/x.dart
    re.compile(r"""^\s*(?:import|export|part)\s+['"](?!package:|dart:)([^'"]+)['"]""", re.M),  # Dart relative
    re.compile(r"""^\s*from\s+([\w.]+)\s+import\b""", re.M),                     # Python: from a.b import c
    re.compile(r"""(?:from|require\()\s*['"](\.{1,2}/[^'"]+)['"]""", re.M),          # JavaScript / TypeScript relative
)


def _imports(path: str, content: str, files: set[str]) -> list[str]:
    """Repository files that a file imports (Dart, Python, JavaScript): the code it builds on."""
    import posixpath
    out = []
    folder = posixpath.dirname(path)
    for i, pattern in enumerate(IMPORT_PATTERNS):
        for target in pattern.findall(content):
            if i == 0:
                candidates = [f"lib/{target}"]
            elif i == 1 or i == 3:
                base = posixpath.normpath(posixpath.join(folder, target))
                candidates = [base, base + ".js", base + ".ts", base + "/index.js", base + "/index.ts"]
            else:
                base = target.replace(".", "/")
                candidates = [base + ".py", base + "/__init__.py"]
            out += [c for c in candidates if c in files][:1]
    return out


def _named_files(texts: list[str], files: list[str]) -> list[str]:
    """Files whose names the task mentions: CountryConfigService -> .../country_config_service.dart (or .py, ...)."""
    names = set()
    for text in texts:
        for word in re.findall(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b", text or ""):
            names.add(re.sub(r"(?<!^)(?=[A-Z])", "_", word).lower())
        names |= {w.lower() for w in re.findall(r"\b[a-z0-9]+(?:_[a-z0-9]+)+\b", text or "")}
    return [f for f in files if f.rsplit("/", 1)[-1].rsplit(".", 1)[0] in names and not f.startswith("qa/")]


def _branch_changes(db: Session, task: Task, ws: repos.TaskWorkspace) -> list[str]:
    """Files the task changed on its branch: earlier executions (committed) and this one's attempts (not yet)."""
    sprint = db.get(Sprint, task.sprint_id) if task.sprint_id else None
    try:
        base = repos.git(["merge-base", "HEAD", f"sprint/{sprint.key}"], ws.root, check=False) if sprint else ""
        changed = repos.git(["diff", "--name-only", base], ws.root, check=False).splitlines() if base else []
        changed += repos.git(["ls-files", "--others", "--exclude-standard"], ws.root, check=False).splitlines()
    except (repos.RepoError, OSError):
        return []
    return [p for p in changed if p and not repos.is_generated(p)]


def _context_files(db: Session, task: Task, ws: repos.TaskWorkspace) -> list[str]:
    """The files whose content the developer sees, most needed first: the task's own files (its previous attempts),
    the files the task names, the code those files import, the files of the tasks it depends on, then README.md."""
    files = ws.list_files(limit=5000)
    known = set(files)
    previous = db.scalar(select(TaskExecution).where(TaskExecution.task_id == task.id, TaskExecution.status != "queued",
                                                     TaskExecution.status != "running")
                         .order_by(TaskExecution.created_at.desc()))
    own = [p for p in [*_branch_changes(db, task, ws), *(previous.changed_files if previous else [])] if p in known]
    story = task.story
    named = _named_files([task.title, task.description, *task.acceptance_criteria,
                          story.title if story else "", story.i_want if story else ""], files)
    imported = []
    for path in own + named:
        try:
            imported += _imports(path, ws.read_file(path), known)
        except (policy.PolicyError, OSError):
            continue
    deps = db.scalars(select(Task).join(TaskDependency, TaskDependency.depends_on_id == Task.id)
                      .where(TaskDependency.task_id == task.id)).all()
    from_deps = []
    for dep in deps:
        done = db.scalar(select(TaskExecution).where(TaskExecution.task_id == dep.id, TaskExecution.status == "succeeded")
                         .order_by(TaskExecution.created_at.desc()))
        if done:
            from_deps += [p for p in done.changed_files if p in known]
    lock = ("pubspec.lock", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "composer.lock")
    return [p for p in dict.fromkeys([*own, *named, *imported, *from_deps, "README.md"])
            if not repos.is_generated(p) and not p.endswith(lock)]  # (tool output and lock files tell nothing)


def build_context(db: Session, task: Task, ws: repos.TaskWorkspace, sprint: Sprint, feedback: str | None,
                  with_files: bool = True) -> str:
    """The developer's context. with_files=False for an agent working in the task's folder (app/services/agent_work.py):
    it finds and reads the files itself, so neither the file list nor file contents are given."""
    project = db.get(Project, task.project_id)
    story = task.story
    parts = [language_line(project.language),
             f"# Task {task.key} ({task.type}): {task.title}\n",
             f"Story {story.key}: {story.title}. As {story.as_a}, I want {story.i_want}, so that {story.so_that}.\n",
             "# Acceptance criteria\n" + "\n".join(f"- {c}" for c in task.acceptance_criteria) + "\n",
             testing_level.developer_section(project, db),
             "# Task brief\n" + build_task_brief(db, task).replace("\n# ", "\n## ") + "\n"]
    if with_files:
        parts.append(f"# Repository\nYou work on branch {ws.branch}, created from sprint/{sprint.key}. Files:\n```\n"
                     + "\n".join(ws.list_files()) + "\n```\n")
    from app.services.quality import code_context
    if extra := code_context(db, task):
        parts.append(extra)
    from app.services import project_knowledge as knowledge
    if known := knowledge.context(db, task.project_id, "developer", task):
        parts.append(known)
    budget = MAX_CONTEXT_FILE_CHARS
    shown = []
    for path in (_context_files(db, task, ws) if with_files else []):
        try:
            content = ws.read_file(path)
        except (policy.PolicyError, OSError):
            continue
        if len(content) > budget:  # (too big for what is left: the next, smaller files still fit)
            continue
        budget -= len(content)
        shown.append(f"## {path}\n```\n{content}\n```")
    if shown:
        parts.append("# Current content of relevant files\n" + "\n".join(shown) + "\n")
    conflicts = getattr(ws, "conflicts", None) or []
    if conflicts:  # the sprint's latest work merged into the branch; these files need both sides combined
        shown_conflicts = []
        for path in conflicts[:10]:
            if not with_files:  # (it opens them itself)
                shown_conflicts.append(f"- {path}")
                continue
            try:
                shown_conflicts.append(f"## {path}\n```\n{ws.read_file(path)}\n```")
            except (policy.PolicyError, OSError):
                continue
        parts.append(f"# Merge with sprint/{sprint.key}: resolve these conflicts first\nThe sprint's latest work was "
                     f"merged into your branch. These files have conflict markers (<<<<<<< ======= >>>>>>>): write "
                     f"each one complete, keeping the work of both sides (e.g. every dependency in pubspec.yaml), "
                     f"with no markers left.\n" + "\n".join(shown_conflicts) + "\n")
    notes = _review_notes(db, task)
    if notes:
        parts.append(f"# Feedback from review and testing\n{notes}\n")
    from app.services import task_outputs
    deps = task_outputs.for_dependents(db, task)
    if deps:
        parts.append("# What the tasks this one depends on produced (build on it, reuse it, keep it consistent)\n"
                     + "\n".join(task_outputs.context_lines(deps)) + "\n")
    from app.services import graphics
    use = {"graphic_designer": "graphics: use them as they are, do not redraw",
           "task_ux_designer": "UX: implement this flow, these states and messages",
           "ui_designer": "UI mockup: match its layout, colours, type and states"}
    designs = [f"{graphics.repo_path(task, a, fmt)} ({use.get(a.role, 'design')})"
               for a in graphics.selected(db, task) for fmt in sorted(a.files)]
    if designs:
        parts.append("# Designs chosen by the owner (already in the repository)\n" + "\n".join(f"- {p}" for p in designs) + "\n")
    from app.services import task_inputs
    linked = task_inputs.context_lines(db, task, with_content=False)
    if linked:
        parts.append("# Attachments from other tasks linked by the owner (already in the repository; use these files "
                     "as they are, reference them by these paths, do not redraw or copy them elsewhere)\n"
                     + "\n".join(linked) + "\n")
    if feedback:
        parts.append(feedback)
    return "\n".join(parts)


# --- tests that already failed before the change ----------------------------------------------------------------

_baselines: dict[tuple, set[str] | None] = {}
_baseline_lock = threading.Lock()


def baseline_failures(code: repos.Code, sprint: Sprint, project: Project, part: str | None,
                      argv: list[str], say=None) -> set[str] | None:
    """The tests that fail on the sprint's code as it is now (before this task's change), with the same command; run
    once per sprint commit and command. None when they cannot be read."""
    path = repos.ensure_sprint_branch(code, sprint.key)
    head = repos.git(["rev-parse", "HEAD"], path)
    key = (str(code.project_id), code.part, head, tuple(argv))
    with _baseline_lock:
        if key in _baselines:
            return _baselines[key]
    if say:
        say("info", f"Checking which of these tests already fail on sprint/{sprint.key} ({head[:8]}), before this change")
    ws = repos.TaskWorkspace(path, sprint.key, f"sprint/{sprint.key}", code)
    with repos.lock_for_sprint(code.project_id, sprint.key):
        result = stacks.run(sandbox.current(), ws, argv, project, part)
    failing = set() if result.exit_code == 0 else (None if result.timed_out else test_results.failing_tests(result.output))
    with _baseline_lock:
        _baselines[key] = failing
    return failing


def judge_failures(code, sprint, project, part, argv, output: str, say=None, ws=None,
                   changed: set[str] | None = None) -> tuple[list[str], list[str], list[str]] | None:
    """(new failures, failures that were already there, flaky older tests), or None when the output cannot be judged
    that way. An older test (one this change did not touch) that fails only now is run once more on its own: if it
    passes, it is flaky (timing, order), not broken by the change."""
    failing = test_results.failing_tests(output)
    if not failing:
        return None
    try:
        before = baseline_failures(code, sprint, project, part, argv, say)
    except Exception:  # noqa: BLE001  (no baseline: judged as before)
        log.exception("No baseline for %s", sprint.key)
        return None
    if before is None:
        return None
    new, inherited = failing - before, failing & before
    flaky: set[str] = set()
    def touched(name: str) -> bool:
        path = test_results.test_file(name) or ""
        return bool(path) and any(c == path or c.endswith("/" + path) for c in (changed or set()))
    older = sorted(t for t in new if not touched(t))
    reruns = test_results.rerun_commands(argv, older) if older and ws is not None else []
    if reruns:
        if say:
            say("info", f"Running {len(older)} older test(s) this change did not touch once more, on their own: "
                        f"{'; '.join(older[:6])}")
        outputs, ok = [], True
        for rerun in reruns:
            again = stacks.run(sandbox.current(), ws, rerun, project, part)
            outputs.append(again.output)
            ok = ok and again.exit_code == 0
        if ok:
            flaky = set(older)
        else:  # (only tests the second run shows passing count as flaky; anything unclear still fails)
            parsed = test_results.failing_tests("\n".join(outputs)) or set()
            flaky = set(older) - parsed if parsed & set(older) else set()
    return sorted(new - flaky), sorted(inherited), sorted(flaky)


def _apply(ws: repos.TaskWorkspace, output: DevOutput) -> None:
    for change in output.files:
        if change.action == "delete":
            ws.delete_file(change.path)
        else:
            ws.write_file(change.path, change.content)


def _finish(db: Session, execution: TaskExecution, run: WorkflowRun, status: str, error: str | None = None) -> None:
    execution.status, execution.error = status, error
    execution.finished_at = datetime.now(timezone.utc)
    run.status = "succeeded" if status == "succeeded" else "failed"
    run.current_step = "done"
    run.state_snapshot = {**run.state_snapshot, "error": error}
    if status == "succeeded":  # recorded with the task, for the tasks that depend on it
        from app.services import task_outputs
        db.flush()  # the lookup below must see this execution as succeeded
        task_outputs.refresh(db, db.get(Task, execution.task_id), commit=False)
    db.commit()


def _move(db: Session, task: Task, move: task_flow.Move, actor: str) -> str | None:
    """Move the task; if a person moved it meanwhile, keep their decision and say so."""
    db.refresh(task)
    if task.status != "in_progress":
        return f"{task.key} was moved to {task.status} meanwhile; the agent's result is kept on the execution"
    try:
        task_flow.transition(db, task, move, actor)
    except HTTPException as exc:
        db.rollback()
        return str(exc.detail)
    return None


def run_execution(execution_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        execution = db.get(TaskExecution, execution_id)
        run = db.get(WorkflowRun, execution.workflow_run_id)
        task = db.get(Task, execution.task_id)
        project = db.get(Project, task.project_id)
        sprint = db.get(Sprint, task.sprint_id)
        spec = next(s for s in DEV_AGENT_SPECS if s.key == execution.agent_key)
        if execution.status != "queued":  # stopped before it began
            return
        execution.status, run.status = "running", "running"
        db.commit()
        try:
            code = repos.ensure_code(project, task.part)
            repos.ensure_sprint_branch(code, sprint.key)
            ws = repos.task_worktree(code, task.key, f"sprint/{sprint.key}")
            # the sprint's latest work first (tasks merged since this branch was made): the change must fit it
            ws.conflicts = repos.refresh_task(ws, f"sprint/{sprint.key}")
            execution.base_commit = repos.git(["merge-base", "HEAD", f"sprint/{sprint.key}"], ws.root)
            from app.services import graphics
            design_paths = graphics.inject(db, task, ws)  # the owner's selected graphics, ready to use
            from app.services import task_inputs
            design_paths += task_inputs.inject(db, task, ws)  # attachments of other tasks linked by the owner
            if design_paths:
                run.state_snapshot = {**run.state_snapshot, "design_assets": design_paths}
            if spec.key == "frontend_developer" and (contract := _openapi_for(db, task)):
                for path, content in mock_server.files(contract).items():
                    ws.write_file(path, content)
            db.commit()
            runner = sandbox.current()
            from app.services import console
            say = console.writer(run.id, spec.key)
            say("info", f"Task {task.key} · branch {execution.branch} · worktree {ws.root} · sandbox {execution.backend}")
            models = ModelSelection.model_validate(run.state_snapshot.get("models") or {})
            feedback = None
            output = None
            passed = False
            from app.services import stopping, agent_work
            from app.llm import reading
            in_folder = agent_work.uses_folder(project, spec.key, models.choice_for(spec.key))
            if in_folder:
                say("info", f"{spec.display_name} works in a copy of the branch, like Claude Code in an IDE: it edits "
                            "the files and runs the tests itself")
            for attempt in range(1, settings.dev_max_attempts + 1):
                stopping.check(run.id, spec.key)
                output = None
                if in_folder:  # one working session: it reads, edits and tests by itself
                    output = agent_work.develop(db, task, ws, sprint, spec, run, feedback, models.choice_for(spec.key))
                if output is None:
                    # the project, and a copy of the branch as it is now (each attempt sees the previous one's files)
                    read_path, read_where = reading.folder_for(db, task, ws)
                    context = build_context(db, task, ws, sprint, feedback) + (reading.note(read_where) if read_path else "")
                    with reading.project_folder(read_path):
                        output, _ = run_agent(db, spec, project_id=project.id, workflow_run_id=run.id,
                                              user_message=context, validate=lambda out: check_dev_output(out, task.key),
                                              choice=models.choice_for(spec.key))
                stopping.check(run.id, spec.key)  # stopped while the agent worked: its answer is not used
                problems = check_dev_output(output, task.key)
                if problems and in_folder and attempt < settings.dev_max_attempts:  # (no answer to repair: try again)
                    say("warn", "The change has problems: " + "; ".join(problems))
                    feedback = ("# Previous attempt: the change had problems; fix them\n"
                                + "\n".join(f"- {p}" for p in problems) + "\n")
                    continue
                if problems:
                    raise AgentFailed(spec.key, "; ".join(problems))
                _apply(ws, output)
                say("info", f"Changed files: {', '.join(f.path for f in output.files) if getattr(output, 'files', None) else '–'}")
                say("command", " ".join(output.test_command))
                result = stacks.run(runner, ws, output.test_command, project, task.part)
                say("stdout", policy.tail(result.output, 20000) or "(no output)")
                say("ok" if result.exit_code == 0 else "error",
                    f"exit code {result.exit_code} after {result.duration_ms / 1000:.1f} s"
                    + (" (timed out)" if result.timed_out else ""))
                passed = result.exit_code == 0
                inherited: list[str] = []
                if not passed and not result.timed_out:  # only the failures this change brings count
                    changed = {c.path for c in output.files} | set(ws.diff(execution.base_commit)[0])  # (every attempt's)
                    verdict = judge_failures(code, sprint, project, task.part, output.test_command, result.output, say,
                                             ws=ws, changed=changed)
                    if verdict is not None:
                        new, inherited, flaky = verdict
                        inherited = [*inherited, *[f"{t} (flaky: passed when run again)" for t in flaky]]
                        if not new:
                            passed = True
                            say("warn", f"Only tests that failed before this change, or passed when run again, fail "
                                        f"({len(inherited)}): {'; '.join(inherited[:8])}. Not this change's: it passes.")
                execution.attempts = attempt
                execution.command_log = [*execution.command_log, {**result.as_log(), "attempt": attempt}]
                execution.test_command, execution.test_output, execution.tests_passed = (
                    output.test_command, result.output, passed)
                execution.summary, execution.known_issues = output.summary, output.known_issues + (
                    [f"Already failing before this change (earlier work): {t}" for t in inherited[:10]])
                execution.knowledge = [n.model_dump() for n in (getattr(output, "knowledge", None) or [])]
                db.commit()
                if passed:
                    break
                feedback = (f"# Previous attempt: the tests failed (exit code {result.exit_code})\n"
                            f"Command: {' '.join(output.test_command)}\n```\n{policy.tail(result.output, 8000)}\n```\n"
                            + (f"These tests already failed before your change (earlier work: leave them; they do not "
                               f"count against this task): {'; '.join(inherited[:15])}\n" if inherited else ""))
            execution.changed_files, execution.diff = ws.diff(execution.base_commit)
            if passed:
                execution.commit_sha = ws.commit(output.commit_message) or ws.head()
                _finish(db, execution, run, "succeeded")
                problem = _move(db, task, task_flow.Move(
                    "code_review", note=output.summary,
                    evidence={"execution_id": str(execution.id), "commit": execution.commit_sha, "tests_passed": True,
                              "changed_files": execution.changed_files}), spec.key)
                if problem:
                    execution.error = problem
                    db.commit()
                elif settings.auto_quality:  # phase 6: reviewers, then the Tester
                    from app.services import quality
                    try:
                        quality.start_review(db, db.get(Task, task.id), spec.key)
                    except HTTPException as exc:
                        log.warning("Review of %s did not start: %s", task.key, exc.detail)
            else:
                reason = (f"The tests still fail after {execution.attempts} attempt(s): "
                          f"{test_results.summary(execution.test_output, 700)}")
                _finish(db, execution, run, "failed", reason)
                _move(db, task, task_flow.Move("human_review", note=reason[:2000]), spec.key)
        except Exception as exc:
            from app.services import stopping
            if "ws" in locals() and getattr(ws, "conflicts", None):  # (a merge left for the agent: undone, not kept)
                try:
                    repos.abort_merge(ws.root)
                except Exception:  # noqa: BLE001
                    log.exception("Could not undo the merge in %s", ws.root)
            # stopped (also when the agent's process was killed and its call failed because of it)
            stopped_by = (stopping.clear(execution.workflow_run_id)
                          if isinstance(exc, stopping.Stopped) or stopping.requested_by(execution.workflow_run_id) else None)
            if stopped_by is None and not isinstance(exc, (AgentFailed, repos.RepoError, policy.PolicyError,
                                                           RuntimeError, OSError)):
                return _unexpected(execution_id, exc)
            if stopped_by is not None:  # stopped: the task stays in progress, ready to resume
                db.rollback()
                execution = db.get(TaskExecution, execution_id)
                _finish(db, execution, db.get(WorkflowRun, execution.workflow_run_id), "stopped",
                        f"Stopped by {stopped_by}")
                return
            db.rollback()
            execution = db.get(TaskExecution, execution_id)
            run = db.get(WorkflowRun, execution.workflow_run_id)
            message = str(exc)
            _finish(db, execution, run, "failed", message)
            _move(db, db.get(Task, execution.task_id),
                  task_flow.Move("human_review", note=f"{spec.display_name} could not finish: {message}"[:2000]), spec.key)


def _unexpected(execution_id: uuid.UUID, exc: Exception) -> None:
    """Keep the worker alive; record what happened."""
    log.error("Execution %s failed: %r", execution_id, exc)
    with SessionLocal() as db:
        execution = db.get(TaskExecution, execution_id)
        _finish(db, execution, db.get(WorkflowRun, execution.workflow_run_id), "failed", f"Unexpected error: {exc}")


def stop(db: Session, execution: TaskExecution, actor: str) -> None:
    """Stop a developer agent at work (its process is killed for a non-interactive agent); the task stays in progress."""
    from app.services import stopping
    from app.models.agent import AgentRun
    if execution.status not in ("queued", "running"):
        return
    stopping.request(execution.workflow_run_id, actor)
    running = db.scalar(select(AgentRun).where(AgentRun.workflow_run_id == execution.workflow_run_id,
                                               AgentRun.status == "running").order_by(AgentRun.created_at.desc()))
    if running is not None and running.model_provider == "agent_cli":
        stopping.cancel_bridge_call(str(running.id))
    if execution.status == "queued":  # not started yet: it ends at once
        _finish(db, execution, db.get(WorkflowRun, execution.workflow_run_id), "stopped", f"Stopped by {actor}")


def integrate(db: Session, task: Task) -> str | None:
    """Merge the task branch into the sprint branch when the task is done. 409 on a conflict."""
    execution = db.scalar(task_flow.this_cycle(
        select(TaskExecution).where(TaskExecution.task_id == task.id, TaskExecution.commit_sha.is_not(None)),
        TaskExecution.created_at, db, task).order_by(TaskExecution.created_at.desc()))
    sprint = db.get(Sprint, task.sprint_id) if task.sprint_id else None
    if execution is None or sprint is None:
        return None
    if execution.agent_key == "claude_code":  # done in Claude Code: already on develop, which the sprint takes in
        repos.ensure_sprint_branch(code_parts.code_for_task(db, task), sprint.key)
        return None
    try:
        return repos.merge_task(code_parts.code_for_task(db, task), sprint.key, task.key)
    except repos.RepoError as exc:
        raise HTTPException(status_code=409, detail=f"{exc}. Send the task back to in_progress to rebase it, or "
                                                    "to human_review") from exc


def summary(db: Session, execution: TaskExecution, full: bool = False) -> dict:
    from app.services import provenance
    from app.models.agent import AgentRun
    agent_runs = db.scalars(select(AgentRun.id).where(AgentRun.workflow_run_id == execution.workflow_run_id)
                            .order_by(AgentRun.created_at)).all() if execution.workflow_run_id else []
    info = provenance.lookup(db, list(agent_runs))
    task = db.get(Task, execution.task_id)
    data = {"id": execution.id, "task": task.key, "agent_key": execution.agent_key, "status": execution.status,
            "workflow_run_id": execution.workflow_run_id,
            "backend": execution.backend, "branch": execution.branch, "commit": execution.commit_sha,
            "changed_files": execution.changed_files, "tests_passed": execution.tests_passed,
            "test_command": execution.test_command, "attempts": execution.attempts, "summary": execution.summary,
            "known_issues": execution.known_issues, "error": execution.error, "started_by": execution.started_by,
            "created_at": execution.created_at, "finished_at": execution.finished_at,
            "agent_runs": [info[r] for r in agent_runs if r in info],
            "produced_by": info.get(agent_runs[-1]) if agent_runs else None}
    if full:
        data.update(diff=execution.diff, test_output=execution.test_output, command_log=execution.command_log)
    return data


def recover_interrupted() -> int:
    with SessionLocal() as db:
        items = db.scalars(select(TaskExecution).where(TaskExecution.status.in_(("queued", "running")))).all()
        for execution in items:
            execution.status, execution.error = "failed", "Interrupted by a server restart; run the agent again"
            execution.finished_at = datetime.now(timezone.utc)
        # their runs (and reviews' and tests' runs) left "running" by a restart: nothing works on them any more
        for run in db.scalars(select(WorkflowRun).where(
                WorkflowRun.workflow_type.in_((WORKFLOW_TYPE, "task_review", "task_test")),
                WorkflowRun.status.in_(("queued", "running")))).all():
            run.status, run.current_step = "failed", "done"
            run.state_snapshot = {**(run.state_snapshot or {}), "error": "Interrupted by a server restart"}
        db.commit()
        return len(items)
