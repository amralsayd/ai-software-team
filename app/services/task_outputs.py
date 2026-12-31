"""What a task produced, recorded with the task, and handed to the tasks that depend on it.

    designs      the designs chosen for the task (Graphic, UX, UI), with where they are in the repository
    development  the latest successful development run: summary, changed files, commit, tests, known issues

The record is refreshed when a design is chosen, unchosen, removed or cleared, and when development succeeds. A task's
design roles and developer receive the outputs of the tasks it depends on (`for_dependents`).
"""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.backlog import Task, TaskDependency, TaskExecution
from app.models.design import DesignAsset

ROLE_LABELS = {"graphic_designer": "Graphic Designer", "task_ux_designer": "UX Designer (task)", "ui_designer": "UI Designer"}


def refresh(db: Session, task: Task, commit: bool = True) -> dict:
    from app.services import graphics
    designs = [{"role": a.role, "role_label": ROLE_LABELS.get(a.role, a.role), "name": a.name, "kind": a.kind,
                "concept": a.concept, "palette": a.palette, "design_asset_id": str(a.id),
                "files": [graphics.repo_path(task, a, fmt) for fmt in sorted(a.files)]}
               for a in db.scalars(select(DesignAsset).where(DesignAsset.task_id == task.id, DesignAsset.status == "selected")
                                   .order_by(DesignAsset.role))]
    ex = db.scalar(select(TaskExecution).where(TaskExecution.task_id == task.id, TaskExecution.status == "succeeded")
                   .order_by(TaskExecution.created_at.desc()))
    development = None if ex is None else {
        "summary": ex.summary, "changed_files": ex.changed_files, "commit": ex.commit_sha, "branch": ex.branch,
        "tests_passed": ex.tests_passed, "known_issues": ex.known_issues, "agent": ex.agent_key,
        "finished_at": ex.finished_at.isoformat() if ex.finished_at else None}
    task.outputs = {"designs": designs, "development": development, "updated_at": datetime.now(timezone.utc).isoformat()}
    if commit:
        db.commit()
    return task.outputs


def dependencies(db: Session, task: Task) -> list[Task]:
    ids = db.scalars(select(TaskDependency.depends_on_id).where(TaskDependency.task_id == task.id)).all()
    return list(db.scalars(select(Task).where(Task.id.in_(ids)).order_by(Task.key))) if ids else []


def for_dependents(db: Session, task: Task) -> list[dict]:
    """The recorded outputs of the tasks this task depends on (only those that produced something)."""
    result = []
    for dep in dependencies(db, task):
        out = dep.outputs or {}
        if out.get("designs") or out.get("development"):
            result.append({"key": dep.key, "title": dep.title, "type": dep.type, "status": dep.status, **out})
    return result


def context_lines(items: list[dict], with_files: bool = True) -> list[str]:
    """The dependencies' outputs as lines for an agent's context."""
    lines = []
    for item in items:
        lines.append(f"## {item['key']} ({item['type']}, {item['status'].replace('_', ' ')}): {item['title']}")
        for d in item.get("designs") or []:
            lines.append(f"- {d['role_label']} chose “{d['name']}”: {d['concept']}"
                         + (f" · colours {', '.join(d['palette'])}" if d.get("palette") else "")
                         + (f" · files {', '.join(d['files'])}" if with_files and d.get("files") else ""))
        dev = item.get("development")
        if dev:
            lines.append(f"- Developed ({dev.get('agent')}): {dev.get('summary') or '–'}")
            if with_files and dev.get("changed_files"):
                lines.append(f"  Changed files: {', '.join(dev['changed_files'][:30])}")
            if dev.get("commit"):
                lines.append(f"  Commit {dev['commit'][:12]} · tests {'passed' if dev.get('tests_passed') else 'not passed'}")
            if dev.get("known_issues"):
                lines.append("  Known issues: " + "; ".join(dev["known_issues"][:5]))
    return lines
