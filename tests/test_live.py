"""Optional: real provider round trip. Skipped by default; run with `pytest -m live`."""

from __future__ import annotations

import os

import pytest

from apiagent.agent import build_plan
from apiagent.agent.validation import check_cases
from apiagent.llm import get_client

pytestmark = pytest.mark.live


@pytest.mark.parametrize(
    ("provider", "env"), [("anthropic", "ANTHROPIC_API_KEY"), ("openai", "OPENAI_API_KEY")]
)
def test_real_provider_plans_valid_cases(provider, env, spec):
    if not os.getenv(env):
        pytest.skip(f"{env} is not set")
    plan = build_plan(spec, get_client(provider), endpoints={"POST /orders"})
    assert plan.cases and check_cases(plan.cases, spec) == []
