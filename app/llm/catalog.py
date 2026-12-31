"""Models a user can choose for an analysis, a single agent, or a deliverable."""
import time
from typing import Literal

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.core.config import settings

Effort = Literal["low", "medium", "high", "xhigh", "max"]
EFFORTS: list[str] = ["low", "medium", "high", "xhigh", "max"]

# Cheapest first: Haiku (default), Sonnet, Opus, Fable. `tier` colours the model in the UI.
DEFAULT_CLOUD_MODEL = "claude-haiku-5-5"
CLOUD_MODELS = [
    {"model": "claude-haiku-5-5", "label": "Claude Haiku 5.5", "tier": "haiku",
     "notes": "Default. Fastest and cheapest ($0.10 / $0.50 per million tokens); no refusal fallback."},
    {"model": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5", "tier": "sonnet",
     "notes": "Faster and cheaper than Opus ($2 / $10 per million tokens); good for most agents."},
    {"model": "claude-opus-5-5", "label": "Claude Opus 5.5", "tier": "opus",
     "notes": "Strong analysis quality at moderate cost ($4 / $20 per million input / output tokens)."},
    {"model": "claude-fable-5-2", "label": "Claude Fable 5.2", "tier": "fable",
     "notes": "Most capable; highest cost ($8 / $40 per million tokens); slower on hard tasks."},
]
CLOUD_MODEL_IDS = {m["model"] for m in CLOUD_MODELS}
# Models that accept the server-side refusal fallback parameter.
FALLBACK_MODELS = {"claude-opus-5-5", "claude-fable-5-2", "claude-sonnet-5-5"}


class ModelChoice(BaseModel):
    """provider "simulation" answers like `model` would be named, without calling any model."""
    provider: Literal["anthropic", "ollama", "simulation", "agent_cli", "example"]
    model: str  # agent_cli: "<agent>" or "<agent>:<model>", e.g. "claude" or "claude:sonnet"
    effort: Effort | None = None  # Claude models and Claude Code; default from LLM_CLOUD_EFFORT


# Non-interactive agents the bridge can run, and the model names offered for each ("" = the CLI's own default).
AGENT_CLIS = {
    "claude": {"label": "Claude Code", "models": [("haiku", "Haiku"), ("sonnet", "Sonnet"), ("opus", "Opus"),
                                                  ("", "default model")], "effort": True,
               "notes": "claude -p with tools off and structured output; uses your Claude subscription and its limits."},
    "gemini": {"label": "Gemini CLI", "models": [("", "default model")],
               "notes": "gemini -p; the JSON answer is extracted and validated; uses your Gemini sign-in."},
    "cursor": {"label": "Cursor Agent", "models": [("", "default model")],
               "notes": "cursor-agent -p; the JSON answer is extracted and validated; uses your Cursor plan."},
}
_bridge_cache: dict = {}


def bridge_status(refresh: bool = False) -> dict:
    """{"configured", "reachable", "agents": {name: {...installed, version}}, "error"} (cached for 15 s)."""
    if not refresh and _bridge_cache.get("at", 0) > time.monotonic() - 15:
        return _bridge_cache["data"]
    data = {"configured": bool(settings.agent_bridge_token), "reachable": False, "agents": {}, "error": None,
            "url": settings.agent_bridge_url}
    if not settings.agent_bridge_token:
        data["error"] = "AGENT_BRIDGE_TOKEN is not set: run tools/agent-bridge.sh, then restart the API"
    else:
        from app.llm import agent_cli_provider
        try:
            with httpx.Client(transport=agent_cli_provider._transport, timeout=5) as client:
                response = client.get(f"{settings.agent_bridge_url.rstrip('/')}/health",
                                      headers={"Authorization": f"Bearer {settings.agent_bridge_token}"})
            if response.status_code == 200:
                data.update(reachable=True, agents=response.json().get("agents", {}))
            else:
                data["error"] = f"The agent bridge refused the request ({response.status_code}); check AGENT_BRIDGE_TOKEN"
        except httpx.HTTPError:
            data["error"] = f"The agent bridge is not running at {settings.agent_bridge_url}: start tools/agent-bridge.sh"
    _bridge_cache.update(at=time.monotonic(), data=data)
    return data


def ollama_models() -> list[str] | None:
    """Installed Ollama models, or None if Ollama is not reachable."""
    from app.llm import ollama_provider
    try:
        with httpx.Client(transport=ollama_provider._transport, timeout=3) as client:
            response = client.get(f"{ollama_provider.native_base()}/api/tags")
        response.raise_for_status()
        return sorted(m["name"] for m in response.json().get("models", []))
    except (httpx.HTTPError, ValueError, KeyError):
        return None


def validate_choice(choice: ModelChoice, where: str) -> None:
    if choice.provider == "example":
        raise HTTPException(status_code=422, detail=f"{where}: the example provider is internal")
    if choice.provider in ("anthropic", "simulation"):
        if choice.model not in CLOUD_MODEL_IDS:
            raise HTTPException(status_code=422,
                                detail=f"{where}: unknown Claude model '{choice.model}'. Choose one of {sorted(CLOUD_MODEL_IDS)}")
        return
    if choice.effort is not None and not (choice.provider == "agent_cli" and
                                          AGENT_CLIS.get(choice.model.partition(":")[0], {}).get("effort")):
        raise HTTPException(status_code=422, detail=f"{where}: effort applies to Claude models and Claude Code only")
    if choice.provider == "agent_cli":
        agent, _, model = choice.model.partition(":")
        if agent not in AGENT_CLIS or model not in {m for m, _ in AGENT_CLIS[agent]["models"]}:
            raise HTTPException(status_code=422, detail=f"{where}: unknown non-interactive agent '{choice.model}'")
        status = bridge_status()
        if not status["reachable"]:
            raise HTTPException(status_code=422, detail=f"{where}: {status['error']}")
        if not status["agents"].get(agent, {}).get("installed"):
            raise HTTPException(status_code=422,
                                detail=f"{where}: {AGENT_CLIS[agent]['label']} is not installed where the agent bridge runs")
        return
    installed = ollama_models()
    if installed is None:
        raise HTTPException(status_code=422, detail=f"{where}: Ollama is not reachable at {settings.llm_local_base_url}")
    if choice.model not in installed:
        raise HTTPException(status_code=422, detail=f"{where}: Ollama model '{choice.model}' is not installed")


def default_choice(agent_key: str) -> ModelChoice:
    """What an agent uses when the user does not choose (from the hybrid LLM settings)."""
    cli_agents = {a.strip() for a in settings.agent_cli_agents.split(",") if a.strip()}
    if settings.llm_default_mode == "agent" or agent_key in cli_agents:
        return ModelChoice(provider="agent_cli", model=settings.agent_cli_default)
    if settings.llm_default_mode == "simulation":
        return ModelChoice(provider="simulation", model=settings.llm_cloud_model or DEFAULT_CLOUD_MODEL,
                           effort=settings.llm_cloud_effort)
    local_agents = {a.strip() for a in settings.llm_local_agents.split(",") if a.strip()}
    if settings.llm_default_mode == "local" or (settings.llm_default_mode == "hybrid" and agent_key in local_agents):
        return ModelChoice(provider="ollama", model=settings.llm_local_model or "")
    return ModelChoice(provider="anthropic", model=settings.llm_cloud_model or DEFAULT_CLOUD_MODEL,
                       effort=settings.llm_cloud_effort)


class ModelSelection(BaseModel):
    """`default` applies to every agent; `agents` overrides it for specific agents."""
    default: ModelChoice | None = None
    agents: dict[str, ModelChoice] = {}
    skip: list[str] = Field(default_factory=list, description="Agents that do not run in this analysis")

    def validate_for(self, agent_keys: list[str]) -> None:
        unknown = sorted((set(self.agents) | set(self.skip)) - set(agent_keys))
        if unknown:
            raise HTTPException(status_code=422, detail=f"Unknown agent(s) {unknown}. Valid: {agent_keys}")
        if self.default:
            validate_choice(self.default, "default model")
        for key, choice in self.agents.items():
            validate_choice(choice, f"model for {key}")

    def choice_for(self, agent_key: str) -> ModelChoice | None:
        return self.agents.get(agent_key) or self.default
