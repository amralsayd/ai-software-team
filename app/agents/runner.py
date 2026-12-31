"""Runs one agent: call the model, validate, repair once, and record everything.

Every model call is stored as an AgentRunAttempt (system prompt, full input, raw output,
parsed output, validation problems, model, effort, tokens, duration) so the history of what
each agent saw and answered is kept for later review, comparison, and reuse.
"""
import json
import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.agents.specs import PROMPT_VERSION, AgentSpec
from app.core.config import settings
from app.llm.base import LLMError, LLMOutputInvalid
from app.llm.catalog import ModelChoice
from app.llm.router import provider_for
from app.models.agent import AgentRun, AgentRunAttempt
from app.services import console
from app.services import skills as skill_service

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 2  # first answer + one repair

Validator = Callable[[BaseModel], list[str]]


class AgentFailed(Exception):
    def __init__(self, agent_key: str, message: str):
        super().__init__(f"{agent_key}: {message}")
        self.agent_key = agent_key
        self.message = message


def _repair_message(original: str, problems: list[str], previous: str | None = None) -> str:
    listed = "\n".join(f"- {p}" for p in problems)
    shown = f"\n\n# Your previous answer\n```json\n{previous}\n```" if previous else ""
    return (f"{original}{shown}\n\n# Your previous answer had problems\n{listed}\n\n"
            "Answer again with a complete, corrected output that fixes every problem above.")


def run_agent(db: Session, spec: AgentSpec, *, project_id: uuid.UUID, workflow_run_id: uuid.UUID,
              user_message: str, validate: Validator | None = None,
              choice: ModelChoice | None = None, use_skills: bool = True,
              images: list[dict] | None = None) -> tuple[BaseModel, list[str]]:
    """
    user_message = user_message.replace("\x00", "")  # (a NUL byte cannot be stored, and means nothing to a model)Return the validated output and any warnings that remained after the repair attempt.

    The agent applies the skills bound to it in this project (their instructions are added to its
    system prompt). Repairs and remaining warnings become feedback for those skills.
    """
    try:
        provider = provider_for(spec.key, choice)
    except LLMError as exc:
        raise AgentFailed(spec.key, str(exc)) from exc
    skills = skill_service.skills_for_agent(db, project_id, spec.key) if use_skills else []
    system_prompt = "\n\n".join(p for p in (spec.system_prompt, skill_service.skills_prompt(skills)) if p)
    used_skills = skill_service.skill_refs(skills)
    run = AgentRun(agent_key=spec.key, project_id=project_id, workflow_run_id=workflow_run_id, status="running",
                   prompt_version=PROMPT_VERSION, model_provider=provider.name, model_name=provider.model,
                   skills=used_skills,
                   input_payload={"user_message": user_message, "effort": provider.effort, "images": len(images or []),
                                  "model_choice": choice.model_dump() if choice else None},
                   started_at=datetime.now(timezone.utc))
    db.add(run)
    db.commit()

    message = user_message
    totals = {"input": 0, "output": 0}
    started = time.monotonic()
    say = console.writer(workflow_run_id, spec.key)
    provider.console = say  # providers that run a process (agent CLIs) stream its output here
    warnings: list[str] = []
    result = None
    try:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            run.attempts = attempt
            record = AgentRunAttempt(agent_run_id=run.id, attempt=attempt, provider=provider.name, model=provider.model,
                                     effort=provider.effort, system_prompt=system_prompt, user_message=message,
                                     problems=[])
            db.add(record)
            call_started = time.monotonic()
            provider.call_id = str(run.id)  # lets the Stop button cancel a non-interactive agent's process
            say("info", f"▶ {spec.display_name} · attempt {attempt} · {provider.name} · {provider.model}"
                        f"{f' · effort {provider.effort}' if provider.effort else ''}"
                        f"{f' · skills: ' + ', '.join(s['name'] for s in used_skills) if used_skills else ''}")
            where = default_execution(provider)
            if provider.name != "agent_cli":
                say("info", f"  {where['where']}" + (f" → {where['endpoint']}" if where.get("endpoint") else "")
                    + f" · input {len(message):,} characters")
            try:
                result = provider.generate(system=system_prompt, user=message, output_type=spec.output_type,
                                           images=images, web_search=spec.web_research and settings.llm_web_research)
            except LLMOutputInvalid as exc:
                record.execution = exc.execution or default_execution(provider)
                record.raw_output, record.error = exc.raw_text, str(exc)
                record.input_tokens, record.output_tokens = exc.input_tokens, exc.output_tokens
                record.duration_ms = int((time.monotonic() - call_started) * 1000)
                totals["input"] += exc.input_tokens or 0
                totals["output"] += exc.output_tokens or 0
                db.commit()
                say("warn", f"The answer did not match the expected format ({record.duration_ms / 1000:.1f} s): {exc}")
                if attempt == MAX_ATTEMPTS:
                    raise AgentFailed(spec.key, str(exc)) from exc
                message = _repair_message(user_message, [str(exc)])
                continue
            except LLMError as exc:
                record.execution = getattr(exc, "execution", None) or default_execution(provider)
                record.error = str(exc)
                record.duration_ms = int((time.monotonic() - call_started) * 1000)
                db.commit()
                say("error", f"{spec.display_name} failed after {record.duration_ms / 1000:.1f} s: {exc}")
                raise
            parsed = result.output.model_dump(mode="json")
            problems = validate(result.output) if validate else []
            record.raw_output, record.parsed_output, record.problems = (result.raw_text or "").replace("\x00", ""), parsed, problems
            record.model = result.model
            record.execution = result.execution or default_execution(provider)
            record.input_tokens, record.output_tokens = result.input_tokens, result.output_tokens
            record.duration_ms = int((time.monotonic() - call_started) * 1000)
            totals["input"] += result.input_tokens or 0
            totals["output"] += result.output_tokens or 0
            run.model_name = result.model
            db.commit()
            say("ok", f"{spec.display_name} answered in {record.duration_ms / 1000:.1f} s · {result.model} · tokens "
                      f"{result.input_tokens if result.input_tokens is not None else '–'} in / "
                      f"{result.output_tokens if result.output_tokens is not None else '–'} out")
            if problems:
                say("warn", ("Needs repair: " if attempt < MAX_ATTEMPTS else "Still has problems: ") + "; ".join(problems))
            if problems and attempt < MAX_ATTEMPTS:
                skill_service.record_feedback(db, project_id, used_skills, spec.key, workflow_run_id, "validation_repair",
                                              f"{spec.display_name} output needed repair: " + "; ".join(problems))
                message = _repair_message(user_message, problems, json.dumps(parsed, ensure_ascii=False, separators=(",", ":")))
                continue
            if problems:
                skill_service.record_feedback(db, project_id, used_skills, spec.key, workflow_run_id, "warning",
                                              f"{spec.display_name} output still had problems: " + "; ".join(problems))
            warnings = problems
            break
    except LLMError as exc:
        _finish(db, run, totals, error=str(exc))
        raise AgentFailed(spec.key, str(exc)) from exc
    except AgentFailed as exc:
        _finish(db, run, totals, error=exc.message)
        raise
    except Exception as exc:  # an unexpected error (e.g. the database refused a value): the call ends as failed,
        db.rollback()          # never left "running", and the caller handles it like any failed agent
        logger.exception("%s failed unexpectedly", spec.key)
        _finish(db, run, totals, error=f"Unexpected error: {exc}"[:2000])
        console.write(workflow_run_id, "error", f"{spec.display_name} failed: unexpected error: {str(exc).splitlines()[0][:300]}", spec.key)
        raise AgentFailed(spec.key, f"Unexpected error: {str(exc).splitlines()[0][:500]}") from exc

    run.output_payload = {"output": result.output.model_dump(mode="json"), "warnings": warnings,
                          "duration_seconds": round(time.monotonic() - started, 2)}
    _finish(db, run, totals)
    return result.output, warnings


def default_execution(provider) -> dict:
    """Where a call ran when the provider did not say: a process in the API container, or an HTTP endpoint."""
    if provider.name == "anthropic":
        return {"kind": "http", "where": "Claude API (Anthropic)",
                "endpoint": settings.llm_cloud_base_url or "https://api.anthropic.com", "terminal": None}
    if provider.name == "ollama":
        from app.llm.ollama_provider import native_base
        return {"kind": "http", "where": "Ollama (local model server)", "endpoint": native_base() + "/api/chat",
                "terminal": None}
    if provider.name == "agent_cli":
        return {"kind": "agent_cli", "where": "Agent bridge on the host", "endpoint": settings.agent_bridge_url,
                "terminal": None}
    return {"kind": "in_process", "where": "API container (ai-team-api), inside the platform's own process",
            "detail": "Simulated answer: no model, terminal or files were involved", "terminal": None}


def _finish(db: Session, run: AgentRun, totals: dict, error: str | None = None) -> None:
    run.status = "failed" if error else "succeeded"
    run.error_message = error
    run.input_tokens = totals["input"] or None
    run.output_tokens = totals["output"] or None
    run.finished_at = datetime.now(timezone.utc)
    db.commit()
