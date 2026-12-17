"""Provider-agnostic LLM interface.

Every provider implements one method: take a system prompt, a user prompt and a Pydantic
model class, and return a validated instance of that class. Callers never see SDK types,
so swapping OpenAI, Anthropic or the offline mock is a one-line configuration change.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    """Raised when a provider cannot return a usable structured response."""


class BaseLLMClient(ABC):
    provider: str = "base"

    def __init__(self, model: str) -> None:
        self.model = model

    @abstractmethod
    def generate_structured(self, *, system: str, prompt: str, schema: type[T]) -> T:
        """Return `schema` populated by the model. Must raise `LLMError` on failure."""

    def __repr__(self) -> str:
        return f"{type(self).__name__}(model={self.model!r})"
