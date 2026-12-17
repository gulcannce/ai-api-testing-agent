"""OpenAI provider.

Uses JSON mode plus local Pydantic validation rather than OpenAI's strict schema mode,
because strict mode rejects optional fields with defaults (used by `Scenario.examples`).
"""

from __future__ import annotations

import json
import os

from pydantic import ValidationError

from apiagent.llm.base import BaseLLMClient, LLMError, T

DEFAULT_MODEL = "gpt-4.1"


class OpenAIClient(BaseLLMClient):
    provider = "openai"

    def __init__(self, model: str | None = None, client: object | None = None) -> None:
        super().__init__(model or os.getenv("OPENAI_MODEL") or DEFAULT_MODEL)
        if client is None:
            try:
                import openai
            except ImportError as exc:  # pragma: no cover - depends on install extras
                raise LLMError(
                    "The 'openai' package is not installed. "
                    "Run: pip install 'ai-api-testing-agent[openai]'"
                ) from exc
            client = openai.OpenAI()
        self._client = client

    def generate_structured(self, *, system: str, prompt: str, schema: type[T]) -> T:
        schema_json = json.dumps(schema.model_json_schema(), indent=None)
        system_with_schema = (
            f"{system}\n\nRespond with a single JSON object that validates against this "
            f"JSON Schema. No prose, no Markdown fences.\n{schema_json}"
        )
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": system_with_schema},
                    {"role": "user", "content": prompt},
                ],
            )
        except Exception as exc:
            raise LLMError(f"OpenAI request failed: {exc}") from exc

        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise LLMError("Response was truncated; the story may be too large.")
        content = choice.message.content or ""
        try:
            return schema.model_validate_json(content)
        except ValidationError as exc:
            # Surfaced to the generator, which retries with the error as feedback.
            raise LLMError(f"OpenAI output did not match the schema:\n{exc}") from exc
