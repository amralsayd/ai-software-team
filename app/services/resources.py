"""Resources: what the platform and each project use on this machine, and the actions to free them.

    system     the disk (workspace, project files), the instances of the platform (their containers: state, CPU,
               memory), the agents' sandboxes, the images (with the projects that use them) and the volumes, from the
               executor (app/execution/resources.py; the API has no Docker access); every project's size and work
    project    its folders (repository, releases, working copies of tasks, sprints and builds), its database rows and
               AI usage, its running work, its sandboxes and its technology's image

Actions:
    containers of the other instances and sandboxes: stop, start, restart, pause (hold), unpause, remove;
    a technology's environment image that no container and no project uses: remove
    a project: stop its work (analyses, sprint runs, developer agents), stop its sandboxes, clean the working copies
    of finished tasks and old builds, or reset every working copy not in use (each comes back from Git when needed).
The instance that runs this website, the volumes (databases, workspaces) and the repositories are never touched here.
"""
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.project import Project
from app.services.audit import record_audit

SIZE_SECONDS = 3.0  # time to measure one folder (a bigger one is shown as "at least")
_cache: dict = {}
_lock = threading.Lock()


# --- measuring --------------------------------------------------------------------------------------------------

def folder_size(path: Path, deadline: float | None = None) -> dict:
    """Bytes and files under a folder (links not followed); complete=False when it took too long."""
    total, files, stack = 0, 0, [str(path)]
    deadline = deadline or time.monotonic() + SIZE_SECONDS
    while stack:
        if time.monotonic() > deadline:
            return {"bytes": total, "files": files, "complete": False}
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return {"bytes": total, "files": files, "complete": True}


def _cached(key: str, seconds: float, make):
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < seconds:
            return hit[1]
    value = make()
    with _lock:
        _cache[key] = (time.monotonic(), value)
    return value


def forget(prefix: str = "") -> None:
    with _lock:
        for key in [k for k in _cache if k.startswith(prefix)]:
            _cache.pop(key, None)


def disk(path: Path) -> dict | None:
    try:
        u = shutil.disk_usage(path)
    except OSError:
        return None
    return {"path": str(path), "total_bytes": u.total, "used_bytes": u.used, "free_bytes": u.free}


# --- the executor -----------------------------------------------------------------------------------------------

def docker_enabled() -> bool:
    return settings.execution_backend == "docker" and bool(settings.executor_token)


def _executor(path: str, body: dict | None = None, timeout: float = 180) -> dict:
    request = urllib.request.Request(settings.executor_url.rstrip("/") + path, data=json.dumps(body or {}).encode(),
                                     method="POST", headers={"Content-Type": "application/json",
                                                             "Authorization": f"Bearer {settings.executor_token}"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        try:
            detail = json.loads(detail).get("error", detail)
        except ValueError:
            pass
        raise HTTPException(status_code=422 if exc.code == 422 else 502, detail=str(detail)[:500]) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise HTTPException(status_code=503, detail=f"The executor is not reachable at {settings.executor_url}") from exc


def docker_report(fresh: bool = False) -> dict | None:
    if not docker_enabled():
        return None
    if fresh:
        forget("docker")
    return _cached("docker", 15, lambda: _executor("/resources"))


# --- one project ------------------------------------------------------------------------------------------------

def _children(path: Path) -> list[dict]:
    if not path.is_dir():
        return []
    deadline = time.monotonic() + SIZE_SECONDS
    out = []
    for child in sorted(path.iterdir()):
        if child.is_dir():
            out.append({"name": child.name, **folder_size(child, deadline)})
        elif child.is_file():
            out.append({"name": child.name, "bytes": child.stat().st_size, "files": 1, "complete": True})
    return sorted(out, key=lambda x: -x["bytes"])


def _worktrees(db: Session, project: Project) -> list[dict]:
    """The working copies the agents use: one per task, sprint and build (each can be made again from Git)."""
    from app.models.backlog import Task, TaskExecution
    from app.execution import repo as repos
    root = repos.dev_root(project.id)
    if not root.is_dir():
        return []
    statuses = dict(db.execute(select(Task.key, Task.status).where(Task.project_id == project.id)).all())
    busy = set(db.scalars(select(Task.key).join(TaskExecution, TaskExecution.task_id == Task.id).where(
        Task.project_id == project.id, TaskExecution.status.in_(("queued", "running")))).all())
    deadline = time.monotonic() + SIZE_SECONDS * 2
    out = []
    for kind in ("tasks", "sprints", "builds", "versions", "setup"):
        for base in [root / kind, *sorted((root / "parts").glob(f"*/{kind}"))]:
            if not base.is_dir():
                continue
            for wt in sorted(base.iterdir()):
                if not wt.is_dir():
                    continue
                status = statuses.get(wt.name) if kind == "tasks" else None
                finished = kind in ("builds", "versions", "setup") or status in ("done", "cancelled") or (
                    kind == "tasks" and status is None)
                out.append({"kind": kind, "name": wt.name, "path": str(wt.relative_to(root)), "task_status": status,
                            "in_use": wt.name in busy, "finished": finished and wt.name not in busy,
                            **folder_size(wt, deadline)})
    return out


def project_usage(db: Session, project: Project) -> dict:
    from app.execution import repo as repos
    from app.models.agent import AgentRun
    from app.models.backlog import Feature, Task, TaskExecution, UserStory
    from app.models.console import ConsoleLine
    from app.models.project import Requirement
    from app.models.workflow import WorkflowRun
    from app.services import stacks, versions

    def measure():
        folder = versions.project_folder(project)
        dev = repos.dev_root(project.id)
        return {"folder": {"path": str(folder), **folder_size(folder), "parts": _children(folder)},
                "working": {"path": str(dev), **folder_size(dev)}}
    sizes = _cached(f"project:{project.id}", 60, measure)
    pid = project.id
    count = lambda model: db.scalar(select(func.count()).select_from(model).where(model.project_id == pid)) or 0  # noqa: E731
    runs = db.scalars(select(AgentRun.id).where(AgentRun.project_id == pid)).all()
    tokens = db.execute(select(func.coalesce(func.sum(AgentRun.input_tokens), 0), func.coalesce(func.sum(AgentRun.output_tokens), 0))
                        .where(AgentRun.project_id == pid)).one()
    run_ids = db.scalars(select(WorkflowRun.id).where(WorkflowRun.project_id == pid)).all()
    console = db.scalar(select(func.count()).select_from(ConsoleLine).where(ConsoleLine.workflow_run_id.in_(run_ids))) if run_ids else 0
    active_runs = db.scalars(select(WorkflowRun).where(WorkflowRun.project_id == pid,
                                                       WorkflowRun.status.in_(("running", "queued", "stopping")))).all()
    active_exec = db.scalar(select(func.count()).select_from(TaskExecution).where(
        TaskExecution.project_id == pid, TaskExecution.status.in_(("queued", "running")))) or 0
    report = None
    try:
        report = docker_report()
    except HTTPException:
        pass
    sandboxes = [c for c in (report or {}).get("containers", []) if c["kind"] == "sandbox" and _belongs(c, project)]
    stack = stacks.stack_of(project) or {}
    image_tag = (stacks.image_for(project) or {}).get("image") or stack.get("image") or ""
    image = next((i for i in (report or {}).get("images", []) if image_tag and image_tag in i["tags"]), None)
    worktrees = _worktrees(db, project)
    from app.services import project_lifecycle
    return {
        "project": {"id": str(pid), "name": project.name, "machine_name": project.machine_name},
        "lifecycle": project_lifecycle.view(db, project),
        "total_bytes": sizes["folder"]["bytes"] + sizes["working"]["bytes"],
        "folder": sizes["folder"], "working": sizes["working"], "worktrees": worktrees,
        "cleanable_bytes": sum(w["bytes"] for w in worktrees if w["finished"]),
        "database": {"requirements": count(Requirement), "features": count(Feature), "stories": count(UserStory),
                     "tasks": count(Task), "agent_runs": len(runs), "console_lines": console or 0,
                     "executions": count(TaskExecution)},
        "ai": {"calls": len(runs), "input_tokens": int(tokens[0]), "output_tokens": int(tokens[1])},
        "work": {"runs": [{"type": r.workflow_type, "status": r.status, "step": r.current_step} for r in active_runs],
                 "executions": active_exec},
        "docker": {"enabled": docker_enabled(), "available": report is not None, "sandboxes": sandboxes,
                   "technology": stack.get("label"), "image": image_tag or None,
                   "image_bytes": image["size_bytes"] if image else None},
    }


def _belongs(container: dict, project: Project) -> bool:
    label = container.get("project") or ""
    return label == str(project.id) or label == f"folder:{project.machine_name}"


# --- the whole system -------------------------------------------------------------------------------------------

def system_usage(db: Session, fresh: bool = False) -> dict:
    from app.execution import repo as repos
    from app.models.backlog import TaskExecution
    from app.models.workflow import WorkflowRun
    from app.services import project_files, stacks
    error, report = None, None
    try:
        report = docker_report(fresh)
    except HTTPException as exc:
        error = exc.detail
    projects = db.scalars(select(Project).order_by(Project.name)).all()
    by_tech: dict[str, list[str]] = {}
    for p in projects:
        image = (stacks.image_for(p) or {}).get("image") or (stacks.stack_of(p) or {}).get("image")
        if image:
            by_tech.setdefault(image, []).append(p.name)
    busy_runs = dict(db.execute(select(WorkflowRun.project_id, func.count()).where(
        WorkflowRun.status.in_(("running", "queued", "stopping"))).group_by(WorkflowRun.project_id)).all())
    busy_exec = dict(db.execute(select(TaskExecution.project_id, func.count()).where(
        TaskExecution.status.in_(("queued", "running"))).group_by(TaskExecution.project_id)).all())
    rows = []
    for p in projects:
        def measure(p=p):
            from app.services import versions
            return folder_size(versions.project_folder(p))["bytes"] + folder_size(repos.dev_root(p.id))["bytes"]
        released = bool(((p.code_settings or {}).get("resources") or {}).get("released_at"))
        rows.append({"id": str(p.id), "name": p.name, "status": p.status, "released": released,
                     "lifecycle": getattr(p, "lifecycle", "plan_first"),
                     "technology": (stacks.stack_of(p) or {}).get("label"),
                     "bytes": _cached(f"project-total:{p.id}", 120, measure),
                     "running": busy_runs.get(p.id, 0) + busy_exec.get(p.id, 0),
                     "sandboxes": sum(1 for c in (report or {}).get("containers", [])
                                      if c["kind"] == "sandbox" and _belongs(c, p))})
    instances: dict[str, dict] = {}
    for c in (report or {}).get("containers", []):
        if c["kind"] != "instance":
            continue
        i = instances.setdefault(c["instance"], {"name": c["instance"], "own": c["instance"] == report["own_instance"],
                                                 "containers": [], "volumes": [], "cpu_percent": 0.0, "memory_bytes": 0})
        i["containers"].append(c)
        i["cpu_percent"] = round(i["cpu_percent"] + (c.get("cpu_percent") or 0), 1)
        i["memory_bytes"] += c.get("memory_bytes") or 0
    for v in (report or {}).get("volumes", []):
        if v["instance"] in instances:
            instances[v["instance"]]["volumes"].append(v)
    for i in instances.values():
        states = {c["state"] for c in i["containers"]}
        i["state"] = "running" if states == {"running"} else "paused" if "paused" in states else \
            "stopped" if not states & {"running", "paused"} else "partly running"
        i["volumes_bytes"] = sum(max(v["size_bytes"], 0) for v in i["volumes"])
    images = [{**img, "projects": (names := sorted({n for t in img["tags"] for n in by_tech.get(t, [])})),
               "removable": img["removable"] and not names}  # (an environment a project uses stays)
              for img in (report or {}).get("images", [])]
    workspace = repos.workspace_root()
    return {
        "disk": [d for d in (disk(workspace), disk(project_files.root()) if project_files.enabled() else None) if d],
        "docker": {"enabled": docker_enabled(), "available": report is not None, "error": error,
                   "own_instance": (report or {}).get("own_instance"), "totals": (report or {}).get("totals")},
        "instances": sorted(instances.values(), key=lambda i: (not i["own"], i["name"])),
        "sandboxes": [c for c in (report or {}).get("containers", []) if c["kind"] == "sandbox"],
        "images": sorted(images, key=lambda i: -i["size_bytes"]),
        "volumes": sorted((report or {}).get("volumes", []), key=lambda v: -max(v["size_bytes"], 0)),
        "projects": sorted(rows, key=lambda r: -r["bytes"]),
        "total_project_bytes": sum(r["bytes"] for r in rows),
    }


# --- actions ----------------------------------------------------------------------------------------------------

def docker_action(db: Session, kind: str, target: str, action: str, actor: str) -> dict:
    if not docker_enabled():
        raise HTTPException(status_code=409, detail="Docker is not used by this installation (EXECUTION_BACKEND)")
    if kind == "image":
        from app.services import stacks
        report = docker_report(fresh=True) or {}
        image = next((i for i in report.get("images", []) if i["id"] == target), None)
        users = sorted({p.name for p in db.scalars(select(Project)).all() for t in (image or {}).get("tags", [])
                        if t in {(stacks.image_for(p) or {}).get("image"), (stacks.stack_of(p) or {}).get("image")}})
        if users:
            raise HTTPException(status_code=409, detail=f"Used by {', '.join(users)}: change their technology first")
    result = _executor("/resources/action", {"kind": kind, "target": target, "action": action}, timeout=150)
    record_audit(db, actor=actor, action=f"resources.{kind}.{action}", entity_type="platform", entity_id=target[:80],
                 after={"target": target, **{k: v for k, v in result.items() if k != "ok"}})
    db.commit()
    forget("docker")
    return result


def project_action(db: Session, project: Project, action: str, actor: str) -> dict:
    if action == "stop_work":
        result = _stop_work(db, project, actor)
    elif action == "stop_sandboxes":
        report = docker_report(fresh=True) or {}
        stopped = []
        for c in report.get("containers", []):
            if c["kind"] == "sandbox" and _belongs(c, project) and c["state"] in ("running", "paused", "created", "exited"):
                _executor("/resources/action", {"kind": "container", "target": c["id"], "action": "remove"})
                stopped.append(c["name"])
        result = {"removed": stopped}
    elif action in ("clean", "reset_worktrees"):
        result = _clean(db, project, everything=action == "reset_worktrees")
    else:
        raise HTTPException(status_code=422, detail="The action is stop_work, stop_sandboxes, clean or reset_worktrees")
    record_audit(db, actor=actor, action=f"resources.project.{action}", entity_type="project", entity_id=project.id,
                 project_id=project.id, after=result)
    db.commit()
    forget(f"project:{project.id}")
    forget(f"project-total:{project.id}")
    forget("docker")
    return {"action": action, **result}


def _stop_work(db: Session, project: Project, actor: str) -> dict:
    from app.models.backlog import TaskExecution
    from app.models.workflow import WorkflowRun
    from app.services import analysis, execution, sprint_run
    out = {"analyses": analysis.stop_all(db, project.id, actor)}
    sprints = []
    for run in db.scalars(select(WorkflowRun).where(WorkflowRun.project_id == project.id,
                                                    WorkflowRun.workflow_type == sprint_run.WORKFLOW_TYPE,
                                                    WorkflowRun.status.in_(("running", "queued")))).all():
        try:
            sprint_run.stop(db, run, actor)
            sprints.append(str(run.id))
        except HTTPException:
            db.rollback()
    executions = []
    for e in db.scalars(select(TaskExecution).where(TaskExecution.project_id == project.id,
                                                    TaskExecution.status.in_(("queued", "running")))).all():
        try:
            execution.stop(db, e, actor)
            executions.append(str(e.id))
        except HTTPException:
            db.rollback()
    return {**out, "sprint_runs": sprints, "executions": executions}


def _clean(db: Session, project: Project, everything: bool) -> dict:
    """Remove working copies (finished ones, or every one not in use); Git keeps every committed change."""
    from app.execution import repo as repos
    from app.services import code_parts
    removed, freed = [], 0
    root = repos.dev_root(project.id)
    codes = [c for c in code_parts.all_codes(project) if c.repo.is_dir()]  # (a project with no code yet has none)
    with repos.lock_for(project.id):
        for wt in _worktrees(db, project):
            if wt["in_use"] or not (wt["finished"] or everything):
                continue
            path = root / wt["path"]
            for code in codes:
                repos.git(["worktree", "remove", "--force", str(path)], code.repo, check=False)
            shutil.rmtree(path, ignore_errors=True)
            removed.append(wt["path"])
            freed += wt["bytes"]
        for code in codes:
            repos.git(["worktree", "prune"], code.repo, check=False)
    return {"removed": removed, "freed_bytes": freed}
