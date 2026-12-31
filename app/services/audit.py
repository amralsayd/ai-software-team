import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.models.audit import AuditLog


def snapshot(obj: Any, fields: tuple[str, ...]) -> dict:
    """JSON-safe copy of selected model fields for before/after audit records."""
    result = {}
    for field in fields:
        value = getattr(obj, field)
        result[field] = str(value) if isinstance(value, uuid.UUID) else value
    return result


def record_audit(db: Session, *, actor: str, action: str, entity_type: str, entity_id: Any,
                 project_id: uuid.UUID | None = None, before: dict | None = None, after: dict | None = None) -> None:
    """Add an audit row to the current transaction; it is committed with the change it describes."""
    db.add(AuditLog(actor=actor, action=action, entity_type=entity_type,
                    entity_id=str(entity_id) if entity_id is not None else None,
                    project_id=project_id, before=before, after=after))
