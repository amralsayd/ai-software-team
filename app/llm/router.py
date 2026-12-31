"""Builds the provider for an agent: the user's choice if given, else the hybrid defaults.

LLM_DEFAULT_MODE=simulation -> simulated agents (no model calls), named after LLM_CLOUD_MODEL
LLM_DEFAULT_MODE=cloud  -> every agent uses Claude
LLM_DEFAULT_MODE=local  -> every agent uses the local Ollama model
LLM_DEFAULT_MODE=hybrid -> agents listed in LLM_LOCAL_AGENTS use local, the rest use Claude
LLM_DEFAULT_MODE=agent  -> every agent uses the non-interactive agent AGENT_CLI_DEFAULT (e.g. Claude Code)
AGENT_CLI_AGENTS lists agents that use the non-interactive agent whatever the mode (e.g. with simulation for the rest).
"""
from app.core.config import settings
from app.llm.base import LLMError, LLMProvider
from app.llm.catalog import ModelChoice, default_choice

_override: LLMProvider | None = None


def set_provider_override(provider: LLMProvider | None) -> None:
    """Force one provider for every agent (used by tests)."""
    global _override
    _override = provider


def provider_for(agent_key: str, choice: ModelChoice | None = None) -> LLMProvider:
    if _override is not None:
        return _override
    choice = choice or default_choice(agent_key)
    if choice.provider == "example":  # "<example>|<model shown>" serves an example project's handwritten answers
        from app.examples.service import ExampleProvider
        example, model = choice.model.split("|", 1)
        return ExampleProvider(example, model)
    if choice.provider == "simulation":
        from app.llm.simulation import SimulationProvider
        return SimulationProvider(model=choice.model, effort=choice.effort)
    if choice.provider == "agent_cli":
        from app.llm.agent_cli_provider import AgentCliProvider
        return AgentCliProvider(choice.model, choice.effort)
    if choice.provider == "ollama":
        from app.llm.ollama_provider import OllamaProvider
        return OllamaProvider(model=choice.model or None)
    if settings.llm_cloud_provider != "anthropic":
        raise LLMError(f"Cloud provider '{settings.llm_cloud_provider}' is not supported; use 'anthropic'")
    from app.llm.anthropic_provider import AnthropicProvider
    return AnthropicProvider(model=choice.model, effort=choice.effort)
