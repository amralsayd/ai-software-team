"""Who produced what: agent + model (+ effort, skills, simulated) for backlog items and reports."""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.deliverable_specs import DELIVERABLE_AGENTS
from app.agents.dev_specs import DEV_AGENT_SPECS
from app.agents.quality_specs import QUALITY_AGENT_SPECS
from app.agents.release_specs import DEVOPS_ENGINEER
from app.agents.inception_specs import INCEPTION_PIPELINE
from app.agents.plan_specs import PLAN_PIPELINE
from app.agents.design_specs import GRAPHIC_DESIGNER, TASK_UX_DESIGNER, UI_DESIGNER
from app.agents.skill_specs import SKILL_IMPROVER
from app.agents.specs import PIPELINE
from app.models.agent import AgentRun

AGENT_NAMES = {spec.key: spec.display_name for spec in [*INCEPTION_PIPELINE, *PIPELINE, *DELIVERABLE_AGENTS, SKILL_IMPROVER,
                                                         *DEV_AGENT_SPECS, *QUALITY_AGENT_SPECS,
                                                         DEVOPS_ENGINEER, *PLAN_PIPELINE, GRAPHIC_DESIGNER,
                                                         TASK_UX_DESIGNER, UI_DESIGNER]}


def describe(run: AgentRun) -> dict:
    return {"agent_run_id": run.id, "agent_key": run.agent_key, "agent": AGENT_NAMES.get(run.agent_key, run.agent_key),
            "provider": run.model_provider, "model": run.model_name,
            "effort": (run.input_payload or {}).get("effort"), "simulated": run.model_provider == "simulation",
            "skills": [f"{s['name']} v{s['version']}" for s in (run.skills or [])]}


def lookup(db: Session, ids) -> dict[uuid.UUID, dict]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {r.id: describe(r) for r in db.scalars(select(AgentRun).where(AgentRun.id.in_(ids))).all()}


def label(info: dict | None) -> str:
    """One line for Markdown reports."""
    if not info:
        return "> Agent: unknown"
    model = f"`{info['model']}`" + (f" · effort {info['effort']}" if info.get("effort") else "")
    sim = " · **simulated**" if info["simulated"] else ""
    skills = f" · skills: {', '.join(info['skills'])}" if info["skills"] else ""
    return f"> Agent: **{info['agent']}** · model {model}{sim}{skills}"


def for_workflow(db: Session, workflow_run_id: uuid.UUID) -> dict[str, dict]:
    runs = db.scalars(select(AgentRun).where(AgentRun.workflow_run_id == workflow_run_id,
                                             AgentRun.status == "succeeded").order_by(AgentRun.created_at)).all()
    return {r.agent_key: describe(r) for r in runs}
