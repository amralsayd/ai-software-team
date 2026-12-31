"""Local models through Ollama's native API (/api/chat), constrained to the agent's JSON schema.

The native API is used (not the OpenAI-compatible one) because only it accepts `options.num_ctx`: Ollama's default
context is a few thousand tokens and it cuts longer prompts silently, which would drop most of an agent's context.
A prompt that cannot fit is refused up front, and one that Ollama reports as filling the whole window is treated as cut.
"""
import copy
import json

import httpx
from pydantic import ValidationError

from app.core.config import settings
from app.llm.base import LLMError, LLMOutputInvalid, LLMResult, T

_transport: httpx.BaseTransport | None = None  # tests
CHARS_PER_TOKEN = 3.5  # conservative estimate for English, Arabic and JSON


def set_transport(transport: httpx.BaseTransport | None) -> None:
    global _transport
    _transport = transport


def native_base(url: str | None = None) -> str:
    return (url or settings.llm_local_base_url).rstrip("/").removesuffix("/v1")


def inline_schema(schema: dict) -> dict:
    """The schema with every $ref replaced by its definition (local models' grammars handle that best)."""
    defs = schema.get("$defs", {})

    def resolve(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(copy.deepcopy(defs[node["$ref"].split("/")[-1]]))
            return {k: resolve(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [resolve(x) for x in node]
        return node
    return resolve(schema)


class OllamaProvider:
    name = "ollama"
    effort = None

    def __init__(self, model: str | None = None, base_url: str | None = None):
        if not (model or settings.llm_local_model):
            raise LLMError("LLM_LOCAL_MODEL is not set")
        self.model = model or settings.llm_local_model
        self.base_url = native_base(base_url)
        self.num_ctx = settings.llm_local_num_ctx

    def generate(self, *, system: str, user: str, output_type: type[T], images: list[dict] | None = None,
                 web_search: bool = False) -> LLMResult:
        # Images and web search are not used with local models; the context text still lists the images.
        from app.llm.anthropic_provider import strict_json_schema
        schema = inline_schema(strict_json_schema(output_type))
        estimate = int((len(system) + len(user) + len(json.dumps(schema))) / CHARS_PER_TOKEN)
        if estimate > self.num_ctx * 0.8:  # leave room for the answer
            raise LLMError(f"The context (about {estimate} tokens) does not fit the local model's window of "
                           f"{self.num_ctx} tokens with room to answer: raise LLM_LOCAL_NUM_CTX (more memory) or "
                           "use another model type for this agent")
        body = {"model": self.model, "stream": False, "format": schema,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "options": {"num_ctx": self.num_ctx, "temperature": settings.llm_local_temperature}}
        try:
            with httpx.Client(transport=_transport, timeout=settings.llm_timeout_seconds) as client:
                response = client.post(f"{self.base_url}/api/chat", json=body)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text[:200]
            raise LLMError(f"Ollama returned HTTP {exc.response.status_code}: {detail}") from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"Could not reach Ollama at {self.base_url}") from exc
        data = response.json()
        tokens = (data.get("prompt_eval_count"), data.get("eval_count"))
        if tokens[0] and tokens[0] >= self.num_ctx - 8:
            raise LLMError(f"Ollama filled the whole {self.num_ctx}-token window: the context was cut. Raise "
                           "LLM_LOCAL_NUM_CTX or use another model type for this agent")
        content = (data.get("message") or {}).get("content")
        try:
            parsed = output_type.model_validate(json.loads(content))
        except (TypeError, json.JSONDecodeError, ValidationError) as exc:
            raise LLMOutputInvalid(f"Local model output did not match {output_type.__name__}", content, *tokens) from exc
        return LLMResult(output=parsed, provider=self.name, model=self.model,
                         input_tokens=tokens[0], output_tokens=tokens[1], raw_text=content)
