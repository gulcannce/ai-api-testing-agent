"""Anthropic (Claude) provider using the SDK's structured-output helper."""

from __future__ import annotations

import os

from apiagent.llm.base import BaseLLMClient, LLMError, T

DEFAULT_MODEL = "claude-opus-5-5"


class AnthropicClient(BaseLLMClient):
    provider = "anthropic"

    def __init__(self, model: str | None = None, client: object | None = None) -> None:
        super().__init__(model or os.getenv("ANTHROPIC_MODEL") or DEFAULT_MODEL)
        if client is None:
            try:
                import anthropic
            except ImportError as exc:  # pragma: no cover - depends on install extras
                raise LLMError(
                    "The 'anthropic' package is not installed. "
                    "Run: pip install 'ai-api-testing-agent[anthropic]'"
                ) from exc
            # Credentials resolve from ANTHROPIC_API_KEY (or an `ant auth login` profile).
            client = anthropic.Anthropic()
        self._client = client

    def generate_structured(self, *, system: str, prompt: str, schema: type[T]) -> T:
        try:
            response = self._client.messages.parse(
                model=self.model,
                max_tokens=16000,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_format=schema,
            )
        except Exception as exc:  # SDK errors are re-raised with a provider-neutral type
            raise LLMError(f"Anthropic request failed: {exc}") from exc

        if response.stop_reason == "refusal":
            raise LLMError("Claude declined the request (stop_reason=refusal).")
        if response.stop_reason == "max_tokens":
            raise LLMError("Response was truncated at max_tokens; the story may be too large.")
        parsed = response.parsed_output
        if parsed is None:
            raise LLMError("Claude returned no structured output.")
        return parsed
