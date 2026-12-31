"""The project folder an agent may read with read-only tools during one call (Claude Code through the agent bridge:
Read, Glob, Grep). Set around the calls of the agents that write, review or test code; the bridge checks the folder is
inside the project files folder (AGENT_BRIDGE_PROJECTS_ROOT)."""
from contextlib import contextmanager
from contextvars import ContextVar

_folder: ContextVar[str | None] = ContextVar("read_folder", default=None)
_work: ContextVar[dict | None] = ContextVar("work_folder", default=None)


def current() -> str | None:
    return _folder.get()


def current_work() -> dict | None:
    """{folder (host path), env, max_turns, timeout} while an agent works in a task's copy (app/services/agent_work.py)."""
    return _work.get()


@contextmanager
def work_folder(work: dict | None):
    token = _work.set(work)
    try:
        yield
    finally:
        _work.reset(token)


@contextmanager
def project_folder(path: str | None):
    token = _folder.set(path)
    try:
        yield
    finally:
        _folder.reset(token)


SNAPSHOTS = ".task-branches"  # in the project folder: a copy of a task's branch, for the agents
MANIFESTS = ".manifests"  # in SNAPSHOTS: what each copy held when it was made (path -> sha1), outside the copy itself
MAX_COPY_BYTES = 2_000_000  # (bigger files are left out of the copy: build output, binaries)


def snapshot(project, task_key: str, ws) -> str | None:
    """Copy the task's worktree as it is now (its branch: develop + the sprint's work + the task's own changes) to
    <project folder>/.task-branches/<task>/, where the agent on the host can read it; None if it cannot be made.
    Made again before every call, so it always shows the code the change is applied to and tested against."""
    import os
    import shutil
    from pathlib import Path
    from app.execution import repo as repos
    from app.services.versions import project_folder as base_of
    import hashlib
    import json
    target = base_of(project) / SNAPSHOTS / task_key
    manifest = {}
    try:
        shutil.rmtree(target, ignore_errors=True)
        root = Path(ws.root)
        for folder, dirs, files in os.walk(root):
            rel = Path(folder).relative_to(root)
            dirs[:] = [d for d in dirs if d != ".git" and not repos.is_generated(str(rel / d) + "/")]
            for name in files:
                path = rel / name
                source = Path(folder) / name
                if repos.is_generated(str(path)) or source.is_symlink() or source.stat().st_size > MAX_COPY_BYTES:
                    continue
                dest = target / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)
                manifest[str(path)] = hashlib.sha1(dest.read_bytes()).hexdigest()
        for folder, dirs, files in os.walk(target):  # (readable by the agent on the host, whoever made it)
            os.chmod(folder, 0o777)
            for name in files:
                os.chmod(os.path.join(folder, name), 0o666)
        manifests = base_of(project) / SNAPSHOTS / MANIFESTS
        manifests.mkdir(parents=True, exist_ok=True)
        (manifests / f"{task_key}.json").write_text(json.dumps(manifest))
        return f"{SNAPSHOTS}/{task_key}"
    except OSError:
        shutil.rmtree(target, ignore_errors=True)
        return None


def drop_snapshot(project, task_key: str) -> None:
    import shutil
    from app.services.versions import project_folder as base_of
    shutil.rmtree(base_of(project) / SNAPSHOTS / task_key, ignore_errors=True)


def folder_for(db, task, ws=None) -> tuple[str | None, str]:
    """(host path the agent may read, what it is), or (None, "") when reading is off or impossible."""
    from app.core.config import settings
    from app.models.project import Project
    from app.services import code_parts, project_files
    from app.services.versions import project_folder as base_of
    if not settings.agents_read_project or not project_files.enabled():
        return None, ""
    project = db.get(Project, task.project_id)
    code = code_parts.code(project, task.part)
    if code.direct and code.task_path(task.key).exists():  # (the task's branch is in the project folder itself)
        worktree = code.task_path(task.key).relative_to(base_of(project))
        return (project_files.host_path(base_of(project)),
                f"the project folder: {worktree}/ is your task's own branch ({code.task_branch(task.key)}), source/ "
                "the code on develop, docs/ and .agent/ the project knowledge, requirements and hand-offs, CLAUDE.md "
                "the overview")
    if ws is not None and (copy := snapshot(project, task.key, ws)):  # isolated mode: a copy of the task's branch
        return (project_files.host_path(base_of(project)),
                f"the project folder: {copy}/ is your task's branch as it is now ({code.task_branch(task.key)}: develop, "
                f"the work of the sprint so far and this task's own changes), the code the change is applied to and "
                f"tested against: read the code there; source/ is develop (older), docs/ and .agent/ hold the project "
                f"knowledge, requirements and hand-offs, CLAUDE.md the overview")
    part = code_parts.part_named(project, task.part)
    base = base_of(project) / part["folder"] if len(code_parts.parts(project)) > 1 else base_of(project)
    return (project_files.host_path(base),
            "the project folder: source/ is the code on develop (your task branch's own changes are not in it; the "
            "files of your branch are listed below), docs/ and .agent/ hold the project knowledge, requirements and "
            "hand-offs, CLAUDE.md the overview")


def note(where: str) -> str:
    return ("\n# Reading the project\nYou can read files with the tools Read, Glob and Grep in the current folder: "
            f"{where}. Look up what you need (existing classes, conventions, how other tasks did it) before writing; "
            "read only what helps. You cannot change files: your answer is the output.\n")


PLANNING_NOTE = ("\n# The project's shared context (read only)\nThe current folder is the project folder, which the "
                 "platform keeps up to date. Read what your part needs before you answer (Read, Glob, Grep): "
                 "CLAUDE.md (overview and technology rules); analysis/BACKLOG.md (every epic, story and task that "
                 "exists, with its status) and analysis/stories/, analysis/tasks/; docs/requirements.md, "
                 "docs/architecture.md, docs/database-schema.md; .agent/project-context.md, .agent/decisions.md, "
                 ".agent/pitfalls.md; source/ (the code on develop). Build on what exists: never plan again a story, "
                 "a task, a screen or a table that is already there; reuse its names, and say what changes.\n")


def for_planning(db, project, agent_key: str, choice) -> tuple[str | None, str]:
    """(host path of the project folder, note) for an analysis or planning agent on Claude Code, which then reads the
    project's shared context itself; (None, "") for other agents, or when the project files are not set up."""
    from app.core.config import settings
    from app.llm.base import LLMError
    from app.llm.router import provider_for
    from app.services import project_files
    from app.services.versions import project_folder as base_of
    if not settings.agents_read_project or not project_files.enabled():
        return None, ""
    try:
        provider = provider_for(agent_key, choice)
    except LLMError:
        return None, ""
    if provider.name != "agent_cli" or getattr(provider, "agent", None) != "claude":
        return None, ""
    try:
        path = project_files.host_path(base_of(project))
    except ValueError:
        return None, ""
    if path:
        project_files.refresh_shared(db, project)  # (the latest backlog and knowledge, before it reads them)
    return (path, PLANNING_NOTE) if path else (None, "")

