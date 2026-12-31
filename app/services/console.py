"""The console of a run: a terminal-style log written while agents and sandboxes work.

Each line is committed in its own session at once, so the UI can follow a run live while the run's own transaction is
still open. Lines are kept with the run (and copied to the project folder as console.log).
"""
import logging
import uuid

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models.console import ConsoleLine

logger = logging.getLogger(__name__)
MAX_LINE = 4000
MAX_LINES_PER_WRITE = 400


def write(workflow_run_id: uuid.UUID | None, stream: str, text: str, agent_key: str | None = None) -> None:
    """Add one or more lines (text is split on newlines). Never raises: the console must not break a run."""
    if workflow_run_id is None or text is None:
        return
    lines = str(text).replace("\x00", "").splitlines() or [""]
    try:
        with SessionLocal() as db:
            for line in lines[:MAX_LINES_PER_WRITE]:
                db.add(ConsoleLine(workflow_run_id=workflow_run_id, agent_key=agent_key, stream=stream,
                                   text=line[:MAX_LINE]))
            if len(lines) > MAX_LINES_PER_WRITE:
                db.add(ConsoleLine(workflow_run_id=workflow_run_id, agent_key=agent_key, stream="info",
                                   text=f"… {len(lines) - MAX_LINES_PER_WRITE} more lines not shown"))
            db.commit()
    except Exception:  # noqa: BLE001
        logger.exception("Could not write to the console of run %s", workflow_run_id)


def writer(workflow_run_id: uuid.UUID | None, agent_key: str | None = None):
    """A `(stream, text)` callback bound to one run and agent, for providers and sandboxes."""
    return lambda stream, text: write(workflow_run_id, stream, text, agent_key)


def lines(db, workflow_run_id: uuid.UUID | list[uuid.UUID], after: int = 0, limit: int = 2000,
          newest: bool = False, before: int | None = None) -> list[ConsoleLine]:
    """One run's lines, or several runs' lines interleaved in the order they were written (ids grow across runs).
    newest: the last `limit` lines (still oldest first), for a console opened on a long run."""
    ids = workflow_run_id if isinstance(workflow_run_id, list) else [workflow_run_id]
    statement = select(ConsoleLine).where(ConsoleLine.workflow_run_id.in_(ids), ConsoleLine.id > after)
    if before:  # (the page before a line: the full log, read backwards)
        statement = statement.where(ConsoleLine.id < before)
    if newest:
        return list(reversed(db.scalars(statement.order_by(ConsoleLine.id.desc()).limit(limit)).all()))
    return list(db.scalars(statement.order_by(ConsoleLine.id).limit(limit)).all())


def as_text(db, workflow_run_id: uuid.UUID) -> str:
    rows = lines(db, workflow_run_id, limit=200_000)
    prefix = {"command": "$ ", "stderr": "! ", "error": "✖ ", "warn": "⚠ ", "ok": "✔ "}
    return "\n".join(f"{r.created_at:%H:%M:%S} [{r.agent_key or '-'}] {prefix.get(r.stream, '')}{r.text}"
                     for r in rows) + ("\n" if rows else "")
