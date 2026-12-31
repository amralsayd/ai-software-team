"""Claude via the official Anthropic SDK, with structured (schema-validated) output."""
import copy

import anthropic
from pydantic import BaseModel, ValidationError

from app.core.config import settings
from app.llm.base import LLMError, LLMOutputInvalid, LLMResult, T
from app.llm.catalog import FALLBACK_MODELS

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, model: str | None = None, effort: str | None = None, client: anthropic.Anthropic | None = None):
        self.model = model or settings.llm_cloud_model or "claude-opus-5-5"
        self.effort = effort or settings.llm_cloud_effort
        # Credentials resolve from the environment (ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, or an `ant` profile).
        self._client = client or anthropic.Anthropic(
            api_key=settings.llm_cloud_api_key or None,
            base_url=settings.llm_cloud_base_url or None,
            timeout=settings.llm_timeout_seconds,
        )

    def generate(self, *, system: str, user: str, output_type: type[T], images: list[dict] | None = None,
                 web_search: bool = False) -> LLMResult:
        content = [{"type": "image", "source": {"type": "base64", "media_type": i["media_type"], "data": i["data"]}}
                   for i in images or []] + [{"type": "text", "text": user}] if images else user
        request = {
            "model": self.model,
            "max_tokens": settings.llm_max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": content}],
            "output_config": {"effort": self.effort,
                              "format": {"type": "json_schema", "schema": strict_json_schema(output_type)}},
        }
        if web_search:
            request["tools"] = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 5}]
        if self.model in FALLBACK_MODELS:
            # If a safety classifier declines, the API retries on a fallback model in the same call.
            request.update(betas=[FALLBACK_BETA], fallbacks="default")
        try:
            response = self._client.beta.messages.create(**request)
        except anthropic.AuthenticationError as exc:
            raise LLMError("Anthropic authentication failed: check ANTHROPIC_API_KEY") from exc
        except anthropic.PermissionDeniedError as exc:
            raise LLMError("The Anthropic API key lacks permission for this model") from exc
        except anthropic.NotFoundError as exc:
            raise LLMError(f"Model '{self.model}' was not found") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("Anthropic rate limit reached; retry later") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("Could not reach the Anthropic API") from exc

        # Check why the model stopped before reading the output: a refusal or a cut-off answer
        # is not schema-valid and must not be treated as a repairable formatting mistake.
        if response.stop_reason == "refusal":
            category = getattr(response.stop_details, "category", None) if response.stop_details else None
            raise LLMError(f"The model declined this request (category: {category or 'unspecified'})")
        if response.stop_reason == "pause_turn":
            raise LLMError("Web research did not finish in one turn; retry the analysis")
        usage = (response.usage.input_tokens, response.usage.output_tokens)
        # With web search the answer follows the search blocks, so the structured output is the last text block.
        texts = [block.text for block in response.content if block.type == "text"]
        text = texts[-1] if texts else None
        if response.stop_reason == "max_tokens":
            raise LLMOutputInvalid("Response was cut off at max_tokens; raise LLM_MAX_TOKENS", text, *usage)
        if text is None:
            raise LLMOutputInvalid(f"No structured output returned for {output_type.__name__}", None, *usage)
        try:
            output = output_type.model_validate_json(text)
        except ValidationError as exc:
            raise LLMOutputInvalid(f"Response did not match {output_type.__name__}: {exc.error_count()} error(s)",
                                   text, *usage) from exc
        return LLMResult(output=output, provider=self.name, model=response.model,
                         input_tokens=usage[0], output_tokens=usage[1], raw_text=text)


def strict_json_schema(model: type[BaseModel]) -> dict:
    """Pydantic schema adapted to structured-output rules: every object closed, every property required."""
    schema = copy.deepcopy(model.model_json_schema())

    def visit(node: dict) -> None:
        """`node` is always a schema; `properties` and `$defs` are maps of name -> schema."""
        node.pop("title", None)
        if node.get("type") == "object" and "properties" in node:
            node["additionalProperties"] = False
            node["required"] = list(node["properties"])
        for key in ("properties", "$defs"):
            for child in node.get(key, {}).values():
                visit(child)
        if isinstance(node.get("items"), dict):
            visit(node["items"])
        for key in ("anyOf", "allOf", "oneOf"):
            for child in node.get(key, []):
                visit(child)

    visit(schema)
    return schema
