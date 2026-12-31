"""Agents that work in the task's folder, like Claude Code in an IDE.

The developer agents and the Tester on Claude Code (through the agent bridge) do not answer with whole files any more.
Each attempt is one Claude Code session in a copy of the task's branch (<project folder>/.task-branches/<task>/, made
by app/llm/reading.py): it reads only what it needs, edits files, and runs the task's tests itself with
tools/task-test.sh, which calls test() below: the copy's changes go into the task's worktree and the tests run in the
platform's sandbox, as every official run does. When the session ends the platform takes the changes from the copy
(compared with what it held when it was made) and goes on as before: its own test run, the judging of failures,
the commit, review and testing.

Every project works this way by default when its agents are Claude Code; a project can choose the former way
(analysis option agent_work = "answer"). API models, Gemini, Cursor Agent and the simulation answer as before (the
simulation works in the folder when SIMULATE_AGENT_WORK is on, for tests).

The test script's token is made for one session, kept only as a hash in the run's state, and dropped when the session
ends; it allows running this task's tests and nothing else.
"""
import hashlib
import hmac
import json
import logging
import os
import secrets
import uuid
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.execution import policy
from app.execution import repo as repos

log = logging.getLogger(__name__)
MODES = ("folder", "answer")
OUTPUT_LIMIT = 30_000  # test output given back to the agent
TEST_RUNNERS = (("flutter", "test"), ("dart", "test"), ("node", "--test"), ("python", "-m", "pytest"))


# --- whether an agent works in the folder ---------------------------------------------------------------------

def mode_of(project) -> str:
    value = (getattr(project, "analysis_options", None) or {}).get("agent_work")
    return value if value in MODES else "folder"


def uses_folder(project, agent_key: str, choice) -> bool:
    """True when this agent works in the task's folder: the project allows it and the agent is Claude Code through
    the agent bridge (or the simulation, when SIMULATE_AGENT_WORK is on), and the project files folder is set up."""
    if mode_of(project) != "folder":
        return False
    from app.llm.router import provider_for
    from app.llm.base import LLMError
    try:
        provider = provider_for(agent_key, choice)
    except LLMError:
        return False
    if provider.name == "simulation":
        return settings.simulate_agent_work
    if provider.name != "agent_cli" or getattr(provider, "agent", None) != "claude":
        return False
    from app.services import project_files
    return project_files.enabled() and bool(settings.project_files_host_path)


# --- the copy and its changes -----------------------------------------------------------------------------------

def copy_path(project, task_key: str) -> Path:
    from app.llm.reading import SNAPSHOTS
    from app.services.versions import project_folder
    return project_folder(project) / SNAPSHOTS / task_key


def changes(project, task_key: str) -> tuple[dict[str, bytes], list[str]]:
    """What the agent changed in the copy since it was made: {path: new content} and the deleted paths."""
    from app.llm.reading import MANIFESTS, SNAPSHOTS
    from app.services.versions import project_folder
    copy = copy_path(project, task_key)
    try:
        manifest = json.loads((project_folder(project) / SNAPSHOTS / MANIFESTS / f"{task_key}.json").read_text())
    except (OSError, ValueError):
        return {}, []
    written: dict[str, bytes] = {}
    for folder, dirs, files in os.walk(copy):
        rel_folder = Path(folder).relative_to(copy)
        dirs[:] = [d for d in dirs if d != ".git" and not repos.is_generated(str(rel_folder / d) + "/")]
        for name in files:
            rel = str(rel_folder / name) if str(rel_folder) != "." else name
            source = Path(folder) / name
            if source.is_symlink() or repos.is_generated(rel):
                continue
            data = source.read_bytes()
            if manifest.get(rel) != hashlib.sha1(data).hexdigest():
                written[rel] = data
    deleted = sorted(p for p in manifest if not (copy / p).exists())
    return written, deleted


def apply(ws: repos.TaskWorkspace, written: dict[str, bytes], deleted: list[str], keep=lambda path: True) -> list[str]:
    """Put the copy's changes into the task's worktree (with the worktree's own safety checks). Returns problems."""
    problems = []
    for path, data in written.items():
        if not keep(path):
            continue
        try:
            try:
                ws.write_file(path, data.decode("utf-8"))
            except UnicodeDecodeError:
                ws.write_bytes(path, data)
        except (policy.PolicyError, OSError) as exc:
            problems.append(f"{path}: {exc}")
    for path in deleted:
        if not keep(path):
            continue
        try:
            ws.delete_file(path)
        except (policy.PolicyError, OSError) as exc:
            problems.append(f"{path}: {exc}")
    return problems


def file_changes(written: dict[str, bytes], deleted: list[str], keep=lambda path: True) -> list:
    """The changes as the agents' FileChange list (text files; a binary file is in the worktree already)."""
    from app.agents.dev_specs import FileChange
    result = []
    for path, data in sorted(written.items()):
        if not keep(path):
            continue
        try:
            result.append(FileChange(path=path, action="write", content=data.decode("utf-8")))
        except UnicodeDecodeError:
            continue
    result += [FileChange(path=p, action="delete") for p in deleted if keep(p)]
    return result


# --- the session's token ----------------------------------------------------------------------------------------

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def open_session(db: Session, run, task, agent_key: str, test_command: list[str], only_qa: bool) -> str:
    from app.models.workflow import WorkflowRun
    token = secrets.token_urlsafe(32)
    run = db.get(WorkflowRun, run.id)
    run.state_snapshot = {**(run.state_snapshot or {}), "work": {
        "hash": _hash(token), "task": task.key, "agent": agent_key, "test_command": test_command, "only_qa": only_qa}}
    db.commit()
    return token


def close_session(db: Session, run) -> None:
    from app.models.workflow import WorkflowRun
    db.rollback()
    run = db.get(WorkflowRun, run.id)
    if run is not None and "work" in (run.state_snapshot or {}):
        run.state_snapshot = {k: v for k, v in run.state_snapshot.items() if k != "work"}
        db.commit()


def work_for(project, task, token: str, run_id) -> dict:
    """What the provider sends to the agent bridge (app/llm/agent_cli_provider.py)."""
    from app.services import project_files
    copy = copy_path(project, task.key)
    try:
        folder = project_files.host_path(copy)
    except ValueError:  # (not in the project files folder: only a simulated agent can work there)
        folder = None
    return {"folder": folder, "local": str(copy),
            "env": {"TASK_TEST_URL": f"{settings.agent_work_api_url.rstrip('/')}{settings.api_v1_prefix}"
                                     f"/agent-work/{run_id}/test",
                    "TASK_TEST_TOKEN": token},
            "max_turns": settings.agent_work_max_turns, "timeout": settings.agent_work_timeout_seconds}


# --- the test script's request ----------------------------------------------------------------------------------

def default_test_command(project, part: str | None, only_qa: bool) -> list[str]:
    from app.services import stacks
    stack = stacks.stack_of(project, part)
    command = list((stack or {}).get("test_command") or ["python", "-m", "unittest", "discover", "-s", "tests"])
    if only_qa and tuple(command[:2]) in (("flutter", "test"), ("dart", "test")):
        return [*command[:2], "qa/"]
    if only_qa and command[:3] == ["node", "--test", "tests/"]:
        return ["node", "--test", "qa/"]
    if only_qa and command[:4] == ["python", "-m", "unittest", "discover"]:
        return ["python", "-m", "unittest", "discover", "-s", "qa", "-p", "test_*.py"]
    return command


def _with_files(command: list[str], files: list[str]) -> list[str]:
    """The command on only these test files, for the runners that take files."""
    if not files:
        return command
    for runner in TEST_RUNNERS:
        if tuple(command[:len(runner)]) == runner:
            flags = [a for a in command[len(runner):] if a.startswith("-") and "=" in a]  # (--x=y: no loose values)
            return [*runner, *flags, *files]
    if command[:4] == ["python", "-m", "unittest", "discover"]:
        return ["python", "-m", "unittest", *[f[:-3].replace("/", ".") for f in files if f.endswith(".py")]]
    return command


def test(db: Session, run_id: uuid.UUID, token: str, files: list[str]) -> dict:
    """tools/task-test.sh: the copy's changes into the task's worktree, then the task's tests in the sandbox."""
    from app.models.backlog import Task
    from app.models.project import Project
    from app.models.workflow import WorkflowRun
    from app.services import code_parts, console, stacks
    from app.execution import sandbox, test_results
    run = db.get(WorkflowRun, run_id)
    work = (run.state_snapshot or {}).get("work") if run else None
    if not work or run.status != "running" or not token or not hmac.compare_digest(work["hash"], _hash(token)):
        raise HTTPException(status_code=403, detail="This test token is not valid (the agent's session has ended)")
    if len(files) > 40:
        raise HTTPException(status_code=422, detail="40 test files at most")
    try:
        files = [policy.check_relative_path(f).rstrip("/") + ("/" if f.endswith("/") else "") for f in files]
    except policy.PolicyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    task = db.scalar(select(Task).where(Task.project_id == run.project_id, Task.key == work["task"]))
    project = db.get(Project, run.project_id)
    if task is None or project is None:
        raise HTTPException(status_code=404, detail="Task not found")
    code = code_parts.code_for_task(db, task)
    ws = code.workspace(task.key)
    only_qa = bool(work.get("only_qa"))
    if only_qa and any(not f.startswith("qa/") for f in files):
        raise HTTPException(status_code=422, detail="The Tester runs its own tests under qa/")
    written, deleted = changes(project, task.key)
    keep = (lambda p: p.startswith("qa/")) if only_qa else (lambda p: not p.startswith("qa/"))
    problems = apply(ws, written, deleted, keep)
    argv = _with_files(list(work.get("test_command") or default_test_command(project, task.part, only_qa)), files)
    say = console.writer(run.id, work.get("agent") or "developer")
    say("command", f"(agent) {' '.join(argv)}")
    result = stacks.run(sandbox.current(), ws, argv, project, task.part, timeout=settings.agent_work_test_timeout_seconds)
    say("ok" if result.exit_code == 0 else "warn", f"(agent) exit code {result.exit_code} after "
                                                   f"{result.duration_ms / 1000:.1f} s"
                                                   + (" (timed out)" if result.timed_out else ""))
    output = test_results.truncate(result.output or "", OUTPUT_LIMIT)
    if result.timed_out:  # (a test waits for something that never comes: say so, so the agent fixes it)
        output = (f"The tests did not finish within {settings.agent_work_test_timeout_seconds} s and were stopped: a "
                  "test is stuck (an endless animation with pumpAndSettle, real I/O under the fake clock, a wait with "
                  "no limit). Run the test files one by one to find it, and fix it.\n\n" + output)
    if problems:
        output = "Changes not taken (fix or remove them):\n" + "\n".join(problems) + "\n\n" + output
    return {"command": argv, "output": output, "exit_code": result.exit_code, "timed_out": bool(result.timed_out)}


def copy_problems(project, task_key: str, keep, need_files: str) -> list[str]:
    """What is wrong with the copy's changes now (checked when the agent answers, so it fixes them in a repair)."""
    from app.agents.test_checks import flutter_test_problems
    written, deleted = changes(project, task_key)
    kept = file_changes(written, deleted, keep)
    problems = [] if kept else [need_files]
    problems += [p for p in flutter_test_problems([f for f in kept if f.action == "write"])]
    return problems


# --- the sessions ------------------------------------------------------------------------------------------------

WORK_NOTE = ("\n# Your folder\nThe current folder is a copy of your task's branch ({branch}): the whole repository as "
             "it is now. The files are not listed here: find what you need with Glob and Grep, read it with Read. "
             "The task's tests run with `{command}` (the test script runs it; give it test files to run only "
             "those).\n")


# the project's shared context (written by the platform into the project folder), by role: what to read first
REQUIRED = {
    "developer": (".agent/pitfalls.md", ".agent/decisions.md", "docs/coding-standards.md", "docs/architecture.md",
                  "docs/database-schema.md"),
    "tester": (".agent/pitfalls.md", "docs/coding-standards.md", "docs/architecture.md"),
}


def shared_note(db: Session, project, task, role: str) -> str:
    """Where the project's shared context is, and what this agent must read before it writes anything: the
    project's pitfalls, decisions and standards, the task's story, and the hand-offs of the tasks it builds on."""
    from app.models.backlog import Task, TaskDependency
    from app.services import project_files
    from app.services.versions import project_folder
    project_files.refresh_shared(db, project)  # (the latest knowledge, hand-offs and backlog, before it reads them)
    base = project_folder(project)
    try:
        where = project_files.host_path(base)
    except ValueError:
        where = None
    where = where or str(base)
    required = [p for p in REQUIRED.get(role, REQUIRED["developer"]) if (base / p).is_file()]
    story = getattr(task, "story", None)
    if story is not None and (base / "analysis" / "stories" / f"{story.key}.md").is_file():
        required.append(f"analysis/stories/{story.key}.md")
    deps = db.scalars(select(Task.key).join(TaskDependency, TaskDependency.depends_on_id == Task.id)
                      .where(TaskDependency.task_id == task.id)).all()
    required += [f".agent/task-handoffs/{k}.md" for k in sorted(deps) if (base / ".agent" / "task-handoffs" / f"{k}.md").is_file()]
    if (base / ".agent" / "task-handoffs" / f"{task.key}.md").is_file():
        required.append(f".agent/task-handoffs/{task.key}.md")  # (its own earlier rounds)
    if not required and not (base / "CLAUDE.md").is_file():
        return ""
    return (f"\n# The project's shared context (read only, in {where}/)\n"
            "The platform keeps this project's knowledge there; it is how every agent of the project works the same "
            "way. Before you change anything, read these files (they override habits from other projects):\n"
            + "\n".join(f"- {where}/{p}" for p in required)
            + "\nWhen you need more, look there too: CLAUDE.md (the overview and the technology rules), docs/ "
              "(requirements, architecture, standards, how to run), .agent/ (project context, decisions, pitfalls, "
              "the hand-off of every finished task), analysis/ (the backlog, every story and task).\n")


def develop(db: Session, task, ws: repos.TaskWorkspace, sprint, spec, run, feedback: str | None, choice):
    """One developer attempt as a working session. Returns the change as a DevOutput (files taken from the copy),
    or None when the copy cannot be made (the caller then asks for an answer the former way)."""
    from app.agents.dev_specs import DevOutput, WorkDevSpec, WorkOutput, check_work_output
    from app.agents.runner import run_agent
    from app.llm import reading
    from app.models.project import Project
    from app.services.execution import build_context
    project = db.get(Project, task.project_id)
    if reading.snapshot(project, task.key, ws) is None:
        return None
    command = default_test_command(project, task.part, only_qa=False)
    context = (build_context(db, task, ws, sprint, feedback, with_files=False)
               + WORK_NOTE.format(branch=ws.branch, command=" ".join(command))
               + shared_note(db, project, task, "developer"))
    working = WorkDevSpec(key=spec.key, display_name=spec.display_name, output_type=WorkOutput,
                          instructions=spec.instructions)
    token = open_session(db, run, task, spec.key, command, only_qa=False)
    try:
        with reading.work_folder(work_for(project, task, token, run.id)), reading.project_folder(None):
            out, _ = run_agent(db, working, project_id=project.id, workflow_run_id=run.id, user_message=context,
                               validate=lambda o: check_work_output(o, task.key) + copy_problems(
                                   project, task.key, lambda p: not p.startswith("qa/"),
                                   "No files changed in the folder: make the change with Edit and Write"),
                               choice=choice)
    finally:
        close_session(db, run)
    written, deleted = changes(project, task.key)
    keep = lambda p: not p.startswith("qa/")  # noqa: E731  (the Tester's tests are not the developer's)
    dropped = sorted(p for p in [*written, *deleted] if not keep(p))
    problems = apply(ws, written, deleted, keep)
    issues = list(out.known_issues) + [f"Not taken: {p}" for p in problems] + (
        [f"Changes to the Tester's tests were dropped: {', '.join(dropped)}"] if dropped else [])
    return DevOutput(summary=out.summary, files=file_changes(written, deleted, keep),
                     test_command=out.test_command or command, commit_message=out.commit_message,
                     known_issues=issues, knowledge=out.knowledge)


def write_tests(db: Session, task, ws: repos.TaskWorkspace, run, context: str, choice):
    """The Tester's session: its qa/ tests, written and run in the copy. Returns a TesterOutput, or None when the copy
    cannot be made."""
    from app.agents.quality_specs import (TESTER, TesterOutput, TesterWorkOutput, TesterWorkSpec,
                                          check_tester_work)
    from app.agents.runner import run_agent
    from app.llm import reading
    from app.models.project import Project
    project = db.get(Project, task.project_id)
    if reading.snapshot(project, task.key, ws) is None:
        return None
    command = default_test_command(project, task.part, only_qa=True)
    working = TesterWorkSpec(key=TESTER.key, display_name=TESTER.display_name, output_type=TesterWorkOutput,
                             instructions=TESTER.instructions)
    token = open_session(db, run, task, TESTER.key, command, only_qa=True)
    try:
        with reading.work_folder(work_for(project, task, token, run.id)), reading.project_folder(None):
            out, _ = run_agent(db, working, project_id=project.id, workflow_run_id=run.id,
                               user_message=context + WORK_NOTE.format(branch=ws.branch, command=" ".join(command))
                               + shared_note(db, project, task, "tester"),
                               validate=lambda o: check_tester_work(o) + copy_problems(
                                   project, task.key, lambda p: p.startswith("qa/"),
                                   "No test files under qa/: write your tests there"),
                               choice=choice)
    finally:
        close_session(db, run)
    written, deleted = changes(project, task.key)
    qa = lambda p: p.startswith("qa/")  # noqa: E731
    return TesterOutput(summary=out.summary, files=[f for f in file_changes(written, [], qa)],
                        test_command=out.test_command or command, cases=out.cases)
