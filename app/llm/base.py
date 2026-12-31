"""Provider-neutral interface every agent uses to call a language model."""
from dataclasses import dataclass
from typing import Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


@dataclass
class LLMResult:
    output: BaseModel
    provider: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    raw_text: str | None = None
    execution: dict | None = None  # where the call ran (endpoint, or host, folder and command line)


class LLMError(Exception):
    """A model call failed in a way the caller should record and surface (not a bug)."""


class LLMOutputInvalid(LLMError):
    """The model answered, but the answer did not match the required schema."""

    def __init__(self, message: str, raw_text: str | None = None,
                 input_tokens: int | None = None, output_tokens: int | None = None, execution: dict | None = None):
        super().__init__(message)
        self.execution = execution
        self.raw_text = raw_text
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class LLMProvider(Protocol):
    name: str
    model: str
    effort: str | None

    def generate(self, *, system: str, user: str, output_type: type[T], images: list[dict] | None = None,
                 web_search: bool = False) -> LLMResult:
        """images: [{"media_type": "image/png", "data": <base64>}]; web_search: allow the model to search the web."""
        ...
