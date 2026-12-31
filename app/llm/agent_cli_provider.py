"""Non-interactive agents (Claude Code, Gemini CLI, Cursor Agent) through the agent bridge on the user's machine.

Same contract as the other providers: the agent's instructions, its context and its output schema go in; a validated
output comes out. Claude Code checks the schema itself (structured output); for the others the bridge extracts the JSON
from the answer. Either way the platform validates it and the runner's repair attempt applies.
"""
import json

import httpx
from pydantic import ValidationError

from app.core.config import settings
from app.llm.base import LLMError, LLMOutputInvalid, LLMResult, T

LABELS = {"claude": "claude-code", "gemini": "gemini-cli", "cursor": "cursor-agent"}
_transport: httpx.BaseTransport | None = None  # tests


def set_transport(transport: httpx.BaseTransport | None) -> None:
    global _transport
    _transport = transport


def _too_long_hint(message: str) -> str:
    if "too long" not in (message or "").lower():
        return ""
    return (f" — the context was over this model's limit; lower AGENT_CONTEXT_MAX_CHARS (now "
            f"{settings.agent_context_max_chars} characters) or choose a model with a larger context")


def parse_choice(value: str) -> tuple[str, str | None]:
    """"claude" or "claude:opus" -> ("claude", "opus")."""
    agent, _, model = value.partition(":")
    return agent, (model or None)


class AgentCliProvider:
    name = "agent_cli"
    effort = None

    def __init__(self, choice: str, effort: str | None = None):
        self.agent, self.cli_model = parse_choice(choice)
        self.effort = effort
        if self.agent not in LABELS:
            raise LLMError(f"Unknown non-interactive agent '{self.agent}'")
        self.model = LABELS[self.agent] + (f":{self.cli_model}" if self.cli_model else "")

    def _client(self, timeout: int | None = None) -> httpx.Client:
        if not settings.agent_bridge_token:
            raise LLMError("AGENT_BRIDGE_TOKEN is not set: start the bridge with tools/agent-bridge.sh and restart the API")
        return httpx.Client(base_url=settings.agent_bridge_url.rstrip("/"), transport=_transport,
                            timeout=(timeout or settings.agent_cli_timeout_seconds) + 30,
                            headers={"Authorization": f"Bearer {settings.agent_bridge_token}"})

    def generate(self, *, system: str, user: str, output_type: type[T], images: list[dict] | None = None,
                 web_search: bool = False) -> LLMResult:
        from app.llm.anthropic_provider import strict_json_schema
        body = {"agent": self.agent, "model": self.cli_model, "effort": self.effort, "call_id": getattr(self, "call_id", None),
                "system": system, "prompt": user,
                "schema": strict_json_schema(output_type), "output_name": output_type.__name__,
                "timeout": settings.agent_cli_timeout_seconds}
        from app.llm import reading
        work = reading.current_work() if self.agent == "claude" else None
        if work:  # like Claude Code in an IDE: edits in the task's copy, runs its tests (checked by the bridge)
            body.update(work_folder=work["folder"], work_env=work["env"], max_turns=work["max_turns"],
                        timeout=work["timeout"])
        elif self.agent == "claude" and (folder := reading.current()):
            body["read_folder"] = folder  # read-only tools in the project folder (checked by the bridge)
        say = getattr(self, "console", None)
        try:
            with self._client(body["timeout"]) as client:
                data = self._streamed(client, body, say) if say else None
                if data is None:
                    response = client.post("/run", json=body)
        except httpx.HTTPError as exc:
            raise LLMError(f"The agent bridge is not reachable at {settings.agent_bridge_url}: start it with "
                           "tools/agent-bridge.sh") from exc
        if data is not None:
            return self._result(data, output_type)
        if response.status_code != 200:
            execution = None
            try:
                detail, execution = response.json().get("error", ""), response.json().get("execution")
            except ValueError:
                detail = response.text[:300]
            error = LLMError(f"Agent bridge ({response.status_code}): {detail}{_too_long_hint(detail)}")
            error.execution = self._execution(execution)
            raise error
        return self._result(response.json(), output_type)

    def _streamed(self, client: httpx.Client, body: dict, say) -> dict | None:
        """Run through /run-stream, passing the agent's terminal output to `say` as it arrives. None when the bridge
        is older and has no stream endpoint (the caller then uses /run)."""
        with client.stream("POST", "/run-stream", json=body) as response:
            if response.status_code == 404:
                return None
            if response.status_code != 200:
                response.read()
                raise LLMError(f"Agent bridge ({response.status_code}): {response.text[:300]}")
            for raw in response.iter_lines():
                if not raw.strip():
                    continue
                event = json.loads(raw)
                if event.get("event") == "line":
                    say(event.get("stream", "stdout"), event.get("text", ""))
                elif event.get("event") == "result":
                    return event
                elif event.get("event") == "error":
                    error = LLMError(f"Agent bridge: {event.get('error', '')}{_too_long_hint(event.get('error', ''))}")
                    error.execution = self._execution(event.get("execution"))
                    raise error
        raise LLMError("The agent bridge closed the connection before the agent finished")

    def _result(self, data: dict, output_type: type[T]) -> LLMResult:
        execution = self._execution(data.get("execution"))
        tokens = (data.get("input_tokens"), data.get("output_tokens"))
        structured = data.get("structured")
        raw = json.dumps(structured, ensure_ascii=False) if structured is not None else (data.get("text") or "")
        if structured is None:
            raise LLMOutputInvalid(f"{data.get('label', self.agent)} did not return a JSON object", raw, *tokens,
                                   execution=execution)
        try:
            output = output_type.model_validate(structured)
        except ValidationError as exc:
            raise LLMOutputInvalid(f"{data.get('label', self.agent)} output did not match {output_type.__name__}: "
                                   f"{str(exc).splitlines()[0]}", raw, *tokens, execution=execution) from exc
        model = self.model + (f" ({data['model']})" if data.get("model") else "")
        return LLMResult(output=output, provider=self.name, model=model[:120], input_tokens=tokens[0],
                         output_tokens=tokens[1], raw_text=raw, execution=execution)

    @staticmethod
    def _execution(reported: dict | None) -> dict:
        return {**(reported or {"kind": "agent_cli", "where": "Agent bridge on the host"}),
                "bridge": settings.agent_bridge_url}
