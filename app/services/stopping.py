"""Stopping a running analysis: the owner stops the current agent, then retries it (often with another model).

The request is kept in memory (one API process). The pipeline checks it before each agent and when an agent returns;
a non-interactive agent's process is also killed through the agent bridge. Outputs of the agents that finished are
kept, so the retry continues from the stopped agent with the same inputs.
"""
import logging
import threading
import uuid

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)
_requested: dict[uuid.UUID, str] = {}
_lock = threading.Lock()


class Stopped(Exception):
    def __init__(self, agent_key: str):
        super().__init__(agent_key)
        self.agent_key = agent_key


def request(run_id: uuid.UUID, actor: str) -> None:
    with _lock:
        _requested[run_id] = actor


def requested_by(run_id: uuid.UUID) -> str | None:
    return _requested.get(run_id)


def clear(run_id: uuid.UUID) -> str | None:
    with _lock:
        return _requested.pop(run_id, None)


def check(run_id: uuid.UUID, agent_key: str) -> None:
    if run_id in _requested:
        raise Stopped(agent_key)


def cancel_bridge_call(call_id: str) -> bool:
    """Kill a running non-interactive agent call on the host (best effort)."""
    if not settings.agent_bridge_token:
        return False
    from app.llm import agent_cli_provider
    try:
        with httpx.Client(transport=agent_cli_provider._transport, timeout=5) as client:
            response = client.post(f"{settings.agent_bridge_url.rstrip('/')}/cancel", json={"call_id": call_id},
                                   headers={"Authorization": f"Bearer {settings.agent_bridge_token}"})
        return response.status_code == 200 and response.json().get("cancelled", False)
    except httpx.HTTPError:
        logger.warning("Could not reach the agent bridge to cancel %s", call_id)
        return False


def stopped_message(db, run, exc: Exception, fallback: str) -> str | None:
    """When the owner stopped the run: mark the agent's run as stopped and return the message for the workflow run."""
    actor = clear(run.id)
    if actor is None:
        return None
    from sqlalchemy import select

    from app.models.agent import AgentRun
    from app.services.provenance import AGENT_NAMES
    agent_key = getattr(exc, "agent_key", None) or run.current_step
    agent_run = db.scalar(select(AgentRun).where(AgentRun.workflow_run_id == run.id, AgentRun.agent_key == agent_key)
                          .order_by(AgentRun.created_at.desc()))
    if agent_run is not None:
        agent_run.status, agent_run.error_message = "stopped", f"Stopped by {actor}"
    run.state_snapshot = {**run.state_snapshot, "stopped": {"agent": agent_key, "by": actor}}
    return (f"Stopped by {actor} during the {AGENT_NAMES.get(agent_key, agent_key)}. The earlier agents' results are "
            "kept: retry it, with another model if you like.")
