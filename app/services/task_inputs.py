"""Linked inputs: the owner links attachments of other tasks (a logo, icons, a UX spec, a UI mockup) to a task.

The task's design roles receive them in their context (graphics with their SVG), and its developer gets the files in
the task's worktree (at the source task's design path) with a note to use them. A link whose design was removed later
shows as no longer available and is skipped.
"""
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.backlog import Task
from app.models.design import DesignAsset
from app.services.audit import record_audit

ROLE_LABELS = {"graphic_designer": "Graphic Designer", "task_ux_designer": "UX Designer (task)", "ui_designer": "UI Designer"}


def _describe(db: Session, asset: DesignAsset) -> dict:
    from app.services import graphics
    source = db.get(Task, asset.task_id)
    return {"design_asset_id": str(asset.id), "task": source.key if source else None,
            "task_title": source.title if source else None, "role": asset.role,
            "role_label": ROLE_LABELS.get(asset.role, asset.role), "name": asset.name, "kind": asset.kind,
            "concept": asset.concept, "palette": asset.palette, "status": asset.status, "formats": sorted(asset.files),
            "files": [graphics.repo_path(source, asset, f) for f in sorted(asset.files)] if source else []}


def linked(db: Session, task: Task) -> list[dict]:
    """The linked inputs, resolved (a removed design is marked unavailable)."""
    result = []
    for link in task.inputs or []:
        asset = db.get(DesignAsset, uuid.UUID(link["design_asset_id"]))
        base = {"note": link.get("note", ""), "added_by": link.get("added_by"), "added_at": link.get("added_at")}
        result.append({**_describe(db, asset), **base, "available": True} if asset is not None else
                      {**base, "design_asset_id": link["design_asset_id"], "available": False,
                       "name": link.get("name"), "task": link.get("task")})
    return result


def available(db: Session, task: Task) -> list[dict]:
    """Attachments of the project's other tasks that can be linked: chosen designs first, then the other variants."""
    assets = db.scalars(select(DesignAsset).where(DesignAsset.project_id == task.project_id, DesignAsset.task_id != task.id,
                                                  DesignAsset.status.in_(("selected", "proposed", "not_selected")))
                        .order_by(DesignAsset.status.desc(), DesignAsset.created_at.desc())).all()
    taken = {link["design_asset_id"] for link in task.inputs or []}
    return [_describe(db, a) for a in assets if str(a.id) not in taken]


def add(db: Session, task: Task, design_asset_id: uuid.UUID, note: str, actor: str) -> list[dict]:
    asset = db.get(DesignAsset, design_asset_id)
    if asset is None or asset.project_id != task.project_id:
        raise HTTPException(status_code=404, detail="Attachment not found in this project")
    if asset.task_id == task.id:
        raise HTTPException(status_code=409, detail="This attachment already belongs to the task")
    if any(link["design_asset_id"] == str(asset.id) for link in task.inputs or []):
        raise HTTPException(status_code=409, detail="This attachment is already linked to the task")
    source = db.get(Task, asset.task_id)
    task.inputs = [*(task.inputs or []), {"design_asset_id": str(asset.id), "note": note or "", "added_by": actor,
                                          "added_at": datetime.now(timezone.utc).isoformat(), "name": asset.name,
                                          "task": source.key if source else None}]
    record_audit(db, actor=actor, action="task.input_linked", entity_type="task", entity_id=task.id,
                 project_id=task.project_id, after={"design_asset_id": str(asset.id), "from": source.key if source else None,
                                                    "name": asset.name})
    db.commit()
    return linked(db, task)


def remove(db: Session, task: Task, design_asset_id: uuid.UUID, actor: str) -> list[dict]:
    before = task.inputs or []
    task.inputs = [link for link in before if link["design_asset_id"] != str(design_asset_id)]
    if len(task.inputs) == len(before):
        raise HTTPException(status_code=404, detail="This attachment is not linked to the task")
    record_audit(db, actor=actor, action="task.input_unlinked", entity_type="task", entity_id=task.id,
                 project_id=task.project_id, after={"design_asset_id": str(design_asset_id)})
    db.commit()
    return linked(db, task)


def context_lines(db: Session, task: Task, with_content: bool = True) -> list[str]:
    """The linked inputs for an agent's context (graphics with their SVG, UX specs with their text)."""
    from app.services import graphics
    lines = []
    for item in [i for i in linked(db, task) if i["available"]]:
        lines.append(f"## {item['role_label']}: “{item['name']}” from {item['task']} ({item['task_title']})"
                     + (f" · colours {', '.join(item['palette'])}" if item.get("palette") else ""))
        lines.append(item["concept"] or "")
        if item.get("note"):
            lines.append(f"How to use it (the owner): {item['note']}")
        lines.append("Files in the repository: " + ", ".join(item["files"]))
        if with_content:
            asset = db.get(DesignAsset, uuid.UUID(item["design_asset_id"]))
            fmt = {"graphic_designer": "svg", "task_ux_designer": "md", "ui_designer": "html"}.get(item["role"])
            text = graphics._read_file(asset, fmt)[:6000] if fmt else ""
            if text:
                lines += [f"```{fmt}", text, "```"]
    return lines


def inject(db: Session, task: Task, ws) -> list[str]:
    """Copy the linked attachments' files into the task's worktree, at their source task's design path."""
    from app.services import graphics
    paths = []
    for item in [i for i in linked(db, task) if i["available"]]:
        asset = db.get(DesignAsset, uuid.UUID(item["design_asset_id"]))
        source = db.get(Task, asset.task_id)
        for fmt in asset.files:
            try:
                data = graphics.asset_path(asset, fmt).read_bytes()
            except FileNotFoundError:
                continue
            path = graphics.repo_path(source, asset, fmt)
            ws.write_bytes(path, data)
            paths.append(path)
    return paths
