"""Test planning agent: one LLM call per endpoint, validated and retried with feedback."""

from __future__ import annotations

from pydantic import ValidationError

from apiagent.agent.prompts import PLANNER_SYSTEM, planner_prompt
from apiagent.agent.schema import DecodeError, PlannedCases, to_test_case
from apiagent.agent.validation import check_cases
from apiagent.llm import BaseLLMClient, LLMError
from apiagent.models import ApiSpec, Category, Endpoint, TestCase, TestPlan

DEFAULT_MAX_ATTEMPTS = 3


class PlanningError(RuntimeError):
    pass


def endpoint_payload(ep: Endpoint) -> dict:
    return ep.model_dump(mode="json", by_alias=True) | {"key": ep.key}


def plan_endpoint(
    spec: ApiSpec, ep: Endpoint, client: BaseLLMClient, max_attempts: int = DEFAULT_MAX_ATTEMPTS
) -> list[TestCase]:
    feedback: str | None = None
    for _ in range(max_attempts):
        try:
            planned = client.generate_structured(
                system=PLANNER_SYSTEM,
                prompt=planner_prompt(endpoint_payload(ep), feedback),
                schema=PlannedCases,
            )
            cases = [to_test_case(p) for p in planned.cases]
        except (LLMError, ValidationError, DecodeError) as exc:
            feedback = str(exc)
            continue
        problems = check_cases(cases, spec)
        problems += [
            f"{c.id}: belongs to {c.endpoint!r}, not {ep.key!r}"
            for c in cases
            if c.endpoint != ep.key
        ]
        if not cases:
            problems.append("no cases returned")
        if not problems:
            return cases
        feedback = "\n".join(f"- {p}" for p in problems)
    raise PlanningError(f"{ep.key}: no valid plan after {max_attempts} attempts:\n{feedback}")


def build_plan(
    spec: ApiSpec,
    client: BaseLLMClient,
    *,
    categories: set[Category] | None = None,
    endpoints: set[str] | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> TestPlan:
    cases: list[TestCase] = []
    for ep in spec.endpoints:
        if endpoints and ep.key not in endpoints:
            continue
        cases += plan_endpoint(spec, ep, client, max_attempts)
    if categories:
        cases = [c for c in cases if c.category in categories]
    return TestPlan(cases=cases)
