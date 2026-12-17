"""Deterministic offline provider.

No network, no key, same output every time. It is a rule engine behind the LLM interface:
planning requests round-trip through the same prompt and JSON-string schema a real model
gets and are answered by the contract-driven rules in `agent/rules.py`. Root-cause analysis
in mock mode uses the heuristics in `reporter/analysis.py` directly (see `analyze()`).
"""

from __future__ import annotations

import json
import re

from apiagent.llm.base import BaseLLMClient, LLMError, T


def _extract(tag: str, prompt: str) -> dict:
    match = re.search(rf"<{tag}>\n(.*?)\n</{tag}>", prompt, re.DOTALL)
    if not match:
        raise LLMError(f"mock client: no <{tag}> block in prompt")
    return json.loads(match.group(1))


class MockLLMClient(BaseLLMClient):
    provider = "mock"

    def __init__(self, model: str | None = None) -> None:
        super().__init__(model or "rule-based-v1")

    def generate_structured(self, *, system: str, prompt: str, schema: type[T]) -> T:
        # Imports are local to keep the provider layer free of import cycles.
        from apiagent.agent.prompts import ENDPOINT_TAG
        from apiagent.agent.rules import plan_endpoint
        from apiagent.agent.schema import PlannedCases, from_test_case
        from apiagent.models import Endpoint

        if schema is PlannedCases:
            ep = Endpoint.model_validate(_extract(ENDPOINT_TAG, prompt))
            return schema(cases=[from_test_case(c) for c in plan_endpoint(ep)])
        raise LLMError(f"mock client cannot produce {schema.__name__}")
