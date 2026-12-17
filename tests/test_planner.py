from __future__ import annotations

import json

import pytest

from apiagent.agent import PlanningError, build_plan
from apiagent.agent.rules import plan_endpoint
from apiagent.agent.schema import (
    DecodeError,
    PlannedCase,
    PlannedCases,
    from_test_case,
    to_test_case,
)
from apiagent.agent.validation import check_cases
from apiagent.llm import BaseLLMClient, LLMError
from apiagent.models import AuthMode, Category, TestCase


def _by_id(plan):
    return {c.id: c for c in plan.cases}


def test_mock_plan_is_valid_and_unique(spec, plan):
    assert check_cases(plan.cases, spec) == []
    assert len(plan.cases) == len({c.id for c in plan.cases})


def test_every_endpoint_has_a_positive_case(spec, plan):
    positives = {c.endpoint for c in plan.cases if c.category is Category.POSITIVE}
    assert positives == {e.key for e in spec.endpoints}


def test_auth_cases_follow_the_contract(plan):
    auth = [c for c in plan.cases if c.category is Category.AUTH]
    assert not any(c.endpoint == "GET /health" for c in auth)  # public endpoint
    limited = [c for c in auth if c.auth is AuthMode.LIMITED]
    assert [c.endpoint for c in limited] == ["DELETE /books/{book_id}"]  # only one documents 403
    assert all(
        c.expected_status == [401] for c in auth if c.auth in (AuthMode.NONE, AuthMode.INVALID)
    )


def test_boundaries_for_order_quantity(plan):
    cases = _by_id(plan)
    expected = {
        "min-minus-1": (0, [422]),
        "min": (1, [201]),
        "max": (10, [201]),
        "max-plus-1": (11, [422]),
    }
    for label, (value, status) in expected.items():
        c = cases[f"createOrder-boundary-quantity-{label}"]
        assert c.body["quantity"] == value
        assert c.expected_status == status
        assert c.target == "quantity"


def test_path_boundary_below_minimum_also_accepts_404(plan):
    assert _by_id(plan)["getBook-boundary-book-id-min-minus-1"].expected_status == [404, 422]


def test_delete_never_probes_valid_boundaries(plan):
    deletes = [
        c for c in plan.cases if c.endpoint.startswith("DELETE") and c.category is Category.BOUNDARY
    ]
    assert deletes and all(c.expected_status != [204] for c in deletes)


def test_negative_cases_for_body(plan):
    cases = _by_id(plan)
    assert cases["createOrder-negative-empty-body"].send_body is False
    assert "quantity" not in cases["createOrder-negative-missing-quantity"].body
    assert cases["createOrder-negative-unknown-field"].body["is_admin"] is True
    assert cases["getBook-negative-book-id-not-found"].path_params == {"book_id": 999999}


def test_fuzz_expectations_never_allow_5xx(plan):
    fuzz = [c for c in plan.cases if c.category is Category.FUZZ]
    assert fuzz
    assert all(max(c.expected_status) < 500 for c in fuzz)
    # bounded integer overflow must be rejected; unbounded may also be accepted
    assert 201 not in _by_id(plan)["createOrder-fuzz-quantity-int-overflow"].expected_status


def test_filters(spec):
    from apiagent.llm import MockLLMClient

    only = build_plan(spec, MockLLMClient(), categories={Category.AUTH}, endpoints={"GET /books"})
    assert {(c.endpoint, c.category) for c in only.cases} == {("GET /books", Category.AUTH)}


def test_planned_case_round_trip(plan):
    for case in plan.cases:
        assert to_test_case(from_test_case(case)) == case


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("body_json", "{not json", "body_json is not valid JSON"),
        ("query_json", "[1, 2]", "query_json must encode a JSON object"),
        ("path_params_json", "{", "path_params_json is not valid JSON"),
    ],
)
def test_decode_errors(plan, field, value, message):
    planned = from_test_case(plan.cases[0]).model_copy(update={field: value})
    with pytest.raises(DecodeError, match=message):
        to_test_case(planned)


def test_case_rejects_authorization_header():
    with pytest.raises(ValueError, match="set `auth`"):
        TestCase(
            id="x",
            endpoint="GET /books",
            category="auth",
            title="t",
            headers={"Authorization": "Bearer leaked"},
            expected_status=[200],
            rationale="r",
        )


def test_validation_catches_plan_mistakes(spec):
    base = {"category": "positive", "title": "t", "expected_status": [200], "rationale": "r"}
    cases = [
        TestCase(id="a", endpoint="GET /nope", **base),
        TestCase(id="b", endpoint="GET /books/{book_id}", **base),
        TestCase(id="b", endpoint="GET /books", path_params={"x": 1}, **base),
        TestCase(id="c", endpoint="GET /books", auth="limited", **base),
    ]
    problems = "\n".join(check_cases(cases, spec))
    assert "unknown endpoint 'GET /nope'" in problems
    assert "missing path params ['book_id']" in problems
    assert "duplicate case id 'b'" in problems
    assert "unknown path params ['x']" in problems
    assert "'limited' auth is only for endpoints that document 403" in problems


class Scripted(BaseLLMClient):
    provider = "scripted"

    def __init__(self, *items):
        super().__init__("s1")
        self.items, self.prompts = list(items), []

    def generate_structured(self, *, system, prompt, schema):
        self.prompts.append(prompt)
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return schema.model_validate(item)


def _good(spec):
    ep = spec.endpoint("GET /health")
    return {"cases": [from_test_case(c).model_dump() for c in plan_endpoint(ep)]}


def test_planner_retries_with_feedback(spec):
    bad = _good(spec)
    bad["cases"][0]["body_json"] = "{broken"
    wrong_endpoint = _good(spec)
    wrong_endpoint["cases"][0]["endpoint"] = "GET /books"
    client = Scripted(bad, wrong_endpoint, _good(spec))
    plan = build_plan(spec, client, endpoints={"GET /health"})
    assert len(plan.cases) == 1
    assert "body_json is not valid JSON" in client.prompts[1]
    assert "belongs to 'GET /books', not 'GET /health'" in client.prompts[2]
    assert '"key": "GET /health"' in client.prompts[0]


def test_planner_gives_up(spec):
    client = Scripted(LLMError("rate limited"), {"cases": []})
    with pytest.raises(PlanningError, match="no cases returned"):
        build_plan(spec, client, endpoints={"GET /health"}, max_attempts=2)


def test_llm_schema_is_accepted_by_anthropic_strict_transform():
    transform = pytest.importorskip("anthropic.lib._parse._transform").transform_schema
    from apiagent.models import RootCause

    for schema in (PlannedCases, RootCause):
        out = transform(schema)
        assert out["additionalProperties"] is False
    assert json.dumps(transform(PlannedCase))  # no free-form fields left
