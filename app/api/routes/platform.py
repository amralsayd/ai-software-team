"""Platform-level settings for admins: status of every model type, simulation failure scenarios."""
import os

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.llm.catalog import AGENT_CLIS, CLOUD_MODELS, bridge_status, ollama_models
from app.services import platform_settings
from app.services.audit import record_audit

router = APIRouter()


class ScenarioUpdate(BaseModel):
    invalid_output: int = Field(default=0, ge=0, le=100)
    refusal: int = Field(default=0, ge=0, le=100)
    dev_test_failure: int = Field(default=0, ge=0, le=100)
    review_finding: int = Field(default=0, ge=0, le=100)
    tester_bug: int = Field(default=0, ge=0, le=100)


@router.get("/models/status")
def models_status():
    """Each way an agent can run, whether it is usable now, and how to make it usable."""
    bridge = bridge_status(refresh=True)
    installed = ollama_models()
    key_set = bool(settings.llm_cloud_api_key or os.environ.get("ANTHROPIC_API_KEY"))
    return {"default_mode": settings.llm_default_mode, "types": [
        {"type": "simulation", "label": "Simulation", "ready": True, "detail": "Built in; answers without calling any model.",
         "items": [{"label": m["label"], "ready": True} for m in CLOUD_MODELS]},
        {"type": "agent_cli", "label": "Non-interactive agents", "ready": bridge["reachable"],
         "detail": bridge["error"] or f"Agent bridge at {bridge['url']}",
         "items": [{"label": spec["label"], "ready": bridge["agents"].get(key, {}).get("installed", False),
                    "version": bridge["agents"].get(key, {}).get("version"), "notes": spec["notes"]}
                   for key, spec in AGENT_CLIS.items()]},
        {"type": "ollama", "label": "Local models (Ollama)", "ready": bool(installed),
         "detail": (f"{len(installed)} model(s) at {settings.llm_local_base_url}; context window {settings.llm_local_num_ctx} tokens"
                    if installed else "Running, but no model is installed (ollama pull <model>)" if installed is not None
                    else f"Not reachable at {settings.llm_local_base_url}: install and start Ollama, then pull a model"),
         "items": [{"label": m, "ready": True} for m in installed or []]},
        {"type": "anthropic", "label": "Claude API", "ready": key_set,
         "detail": "API key set" if key_set else "No API key: set LLM_CLOUD_API_KEY in .env (Claude Console, pay per use)",
         "items": [{"label": m["label"], "ready": key_set, "notes": m["notes"]} for m in CLOUD_MODELS]},
    ]}


@router.get("/simulation/scenarios")
def get_scenarios():
    current = platform_settings.scenarios(refresh=True)
    return [{"key": k, "label": en, "label_ar": ar, "effect": effect, "percent": current[k]}
            for k, (en, ar, effect) in platform_settings.SCENARIOS.items()]


@router.put("/simulation/scenarios")
def set_scenarios(payload: ScenarioUpdate, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    values = platform_settings.save(db, payload.model_dump(), user.username)
    record_audit(db, actor=user.username, action="simulation.scenarios", entity_type="settings", entity_id="simulation",
                 after=values)
    db.commit()
    return get_scenarios()
