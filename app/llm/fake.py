"""Deterministic provider for tests: returns pre-registered outputs per output type."""
import json
from collections.abc import Callable

from pydantic import BaseModel

from app.llm.base import LLMOutputInvalid, LLMResult, T

Responder = Callable[[str, str], BaseModel | dict | Exception]


class FakeProvider:
    name = "fake"
    model = "fake-model"
    effort = None

    def __init__(self, responses: dict[type[BaseModel], BaseModel | dict | list | Responder]):
        self.responses = responses
        self.calls: list[dict] = []

    def generate(self, *, system: str, user: str, output_type: type[T], images: list[dict] | None = None,
                 web_search: bool = False) -> LLMResult:
        self.calls.append({"system": system, "user": user, "output_type": output_type, "images": images or [],
                           "web_search": web_search})
        response = self.responses[output_type]
        if isinstance(response, list):  # consume in order, e.g. [invalid, valid]
            response = response.pop(0) if len(response) > 1 else response[0]
        if callable(response) and not isinstance(response, BaseModel):
            response = response(system, user)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, dict):
            try:
                response = output_type.model_validate(response)
            except Exception as exc:  # mimic a provider that rejects malformed output
                raise LLMOutputInvalid(str(exc), json.dumps(response)) from exc
        return LLMResult(output=response, provider=self.name, model=self.model, input_tokens=100, output_tokens=50,
                         raw_text=response.model_dump_json())
