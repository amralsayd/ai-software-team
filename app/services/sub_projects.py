"""Sub-projects proposed by the analysis: when a requirement needs a separate deliverable that fits none of the
project's sub-projects (another app, a service, a portal), the Solution Architect proposes one with its reason. The
proposal is kept when the analysis is approved, and the owner adds it (the layout expands: app/services/layout.py)
or dismisses it; nothing is created without the owner.

Kept in Project.code_settings["proposed_parts"] = [{name, description, technology, reason, requirement, status}].
"""
import re

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services import code_parts, stacks


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", (name or "").lower()).strip("-_")[:40]
    return slug if slug and slug[0].isalnum() else ""


def context(project) -> str:
    """The project's sub-projects, for the analysis agents."""
    lines = []
    for p in code_parts.parts(project):
        stack = stacks.stack_of(project, p["name"])
        lines.append(f"- {p['name']}" + (f" ({p['folder']}/)" if p["folder"] else "")
                     + (f": {p['description']}" if p["description"] else "") + (f" · {stack['label']}" if stack else ""))
    return "# Sub-projects of this project\n" + "\n".join(lines)


def proposals(project) -> list[dict]:
    return [p for p in (project.code_settings or {}).get("proposed_parts") or [] if p.get("status") == "proposed"]


def record_proposals(db: Session, requirement, architect: dict | None) -> int:
    """Called when an analysis is approved: its architect's new sub-projects wait for the owner's decision."""
    from app.models.project import Project
    items = (architect or {}).get("sub_projects") or []
    if not items:
        return 0
    project = db.get(Project, requirement.project_id)
    existing = {p["name"] for p in code_parts.parts(project)}
    kept = [dict(p) for p in (project.code_settings or {}).get("proposed_parts") or []]
    known = {p["name"] for p in kept}
    added = 0
    for item in items:
        name = _slug(item.get("name", ""))
        if not name or name in existing or name in known:
            continue
        kept.append({"name": name, "description": (item.get("description") or "")[:500],
                     "technology": (item.get("technology") or "")[:300], "reason": (item.get("reason") or "")[:800],
                     "requirement": requirement.key, "status": "proposed"})
        known.add(name)
        added += 1
    if added:
        project.code_settings = {**(project.code_settings or {}), "proposed_parts": kept}
    return added


def _set_status(project, name: str, status: str) -> dict:
    items = [dict(p) for p in (project.code_settings or {}).get("proposed_parts") or []]  # (copies: a change is seen)
    found = next((p for p in items if p["name"] == name and p.get("status") == "proposed"), None)
    if found is None:
        raise HTTPException(status_code=404, detail=f"No sub-project {name} is proposed")
    found["status"] = status
    project.code_settings = {**(project.code_settings or {}), "proposed_parts": items}
    return found


def accept(db: Session, project, name: str, actor: str) -> dict:
    """Add the proposed sub-project (its own folder and repository; the layout expands when it is the second), and
    move to it the open tasks of its requirement that name it."""
    from app.models.backlog import Feature, Task, UserStory
    from app.models.project import Requirement
    found = next((p for p in proposals(project) if p["name"] == name), None)
    if found is None:
        raise HTTPException(status_code=404, detail=f"No sub-project {name} is proposed")
    current = code_parts.settings_of(project)
    new_parts = [*current["parts"], {"name": name, "folder": name, "description": found["description"]}]
    stack = {name: {"preset": "", "notes": found["technology"]}} if found["technology"] else {}
    code_parts.update(db, project, {"parts": new_parts, "stack": stack}, actor)
    db.refresh(project)
    _set_status(project, name, "added")
    moved = []
    requirement = db.scalar(select(Requirement).where(Requirement.project_id == project.id,
                                                      Requirement.key == found["requirement"]))
    if requirement is not None:
        tasks = db.scalars(select(Task).join(UserStory, Task.story_id == UserStory.id)
                           .join(Feature, UserStory.feature_id == Feature.id)
                           .where(Feature.requirement_id == requirement.id,
                                  Task.status.in_(("draft", "backlog", "ready")))).all()
        for task in tasks:
            if code_parts.guess_part(project, task.title, task.description, task.type) == name:
                task.part = name
                moved.append(task.key)
    db.commit()
    return {"added": name, "tasks_moved": moved}


def dismiss(db: Session, project, name: str) -> dict:
    found = _set_status(project, name, "dismissed")
    db.commit()
    return found
