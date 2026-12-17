from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from apiagent.models import AuthMode, CheckName, TestCase, TestPlan
from apiagent.parser import parse_spec
from apiagent.runner import Credentials, RunConfig, run_plan
from apiagent.runner.jsonschema_compat import schema_errors, to_json_schema

SPEC = parse_spec(
    {
        "openapi": "3.0.3",
        "info": {"title": "Mini", "version": "1"},
        "security": [{"bearer": []}],
        "paths": {
            "/items/{item_id}": {
                "get": {
                    "x-sla-ms": 50,
                    "parameters": [
                        {
                            "name": "item_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string"},
                        }
                    ],
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["id", "price"],
                                        "properties": {
                                            "id": {"type": "string"},
                                            "price": {"type": "number", "nullable": True},
                                        },
                                    }
                                }
                            },
                        }
                    },
                },
                "delete": {"responses": {"204": {"description": "gone"}}},
            },
            "/items": {"post": {"responses": {"201": {"description": "created"}}}},
        },
    }
)


def case(**kw) -> TestCase:
    base = {
        "id": "c",
        "endpoint": "GET /items/{item_id}",
        "category": "positive",
        "title": "t",
        "path_params": {"item_id": "a"},
        "expected_status": [200],
        "rationale": "r",
    }
    return TestCase(**(base | kw))


def run(handler, *cases, creds=None, config=None):
    return run_plan(
        SPEC,
        TestPlan(cases=list(cases)),
        base_url="http://api.test",
        transport=httpx.MockTransport(handler),
        creds=creds or Credentials(token="secret-token"),
        config=config or RunConfig(),
    )


def ok_json(body, status=200):
    return lambda request: httpx.Response(status, json=body)


def test_passing_case_records_everything():
    result = run(ok_json({"id": "a", "price": None}), case(query={"verbose": True, "tags": [1, 2]}))
    r = result.results[0]
    assert r.passed and r.outcome == "passed"
    assert {c.name for c in r.checks} == {CheckName.STATUS, CheckName.LATENCY, CheckName.SCHEMA}
    assert r.request.url == "http://api.test/items/a?verbose=true&tags=%5B1%2C+2%5D"
    assert r.response.status == 200 and r.response.body == {"id": "a", "price": None}


def test_token_is_sent_but_never_recorded():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"id": "a", "price": 1})

    result = run(handler, case())
    assert seen["auth"] == "Bearer secret-token"
    assert result.results[0].request.headers["Authorization"] == "Bearer ***"
    assert "secret-token" not in result.model_dump_json()


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (AuthMode.NONE, None),
        (AuthMode.INVALID, "Bearer invalid-token-for-negative-testing"),
        (AuthMode.LIMITED, "Bearer low"),
    ],
)
def test_auth_modes(mode, expected):
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(401, json={})

    run(
        handler,
        case(auth=mode, expected_status=[401]),
        creds=Credentials(token="t", limited_token="low"),
    )
    assert seen["auth"] == expected


def test_limited_case_is_skipped_without_token():
    r = run(ok_json({}), case(auth=AuthMode.LIMITED, expected_status=[403])).results[0]
    assert r.outcome == "skipped" and "API_TOKEN_LIMITED" in r.skipped


def test_status_failure_message():
    r = run(ok_json({"detail": "x"}, 500), case(expected_status=[200, 404])).results[0]
    assert not r.passed
    assert r.failed_checks[0].message == "expected 200 or 404, got 500"


def test_schema_violation_and_nullable():
    r = run(ok_json({"id": 5}), case()).results[0]
    messages = " ".join(c.message for c in r.failed_checks)
    assert "'price' is a required property" in messages
    assert "id: 5 is not of type 'string'" in messages


def test_non_json_body_fails_schema():
    r = run(lambda req: httpx.Response(200, text="<html>"), case()).results[0]
    assert [c.message for c in r.failed_checks] == ["response is not JSON"]


def test_large_body_is_validated_in_full_but_truncated_in_record():
    body = {"id": "x" * 10_000, "price": 1}
    r = run(ok_json(body), case()).results[0]
    assert r.passed
    assert r.response.body_truncated and len(r.response.body) == 4000


def test_latency_uses_endpoint_sla():
    async def slow(request):
        await asyncio.sleep(0.08)
        return httpx.Response(200, json={"id": "a", "price": 1})

    r = run(slow, case()).results[0]
    latency = next(c for c in r.checks if c.name is CheckName.LATENCY)
    assert not latency.passed and "(limit 50 ms)" in latency.message


def test_transport_error():
    def boom(request):
        raise httpx.ConnectError("refused", request=request)

    r = run(boom, case()).results[0]
    assert [c.name for c in r.checks] == [CheckName.TRANSPORT]
    assert "ConnectError" in r.checks[0].message


def test_path_params_are_url_encoded_and_body_sent():
    seen = {}

    def handler(request):
        seen["path"], seen["body"] = request.url.raw_path, request.content
        return httpx.Response(201)

    run(
        handler,
        case(
            id="p",
            endpoint="POST /items",
            path_params={},
            body={"a": 1},
            send_body=True,
            expected_status=[201],
        ),
    )
    assert json.loads(seen["body"]) == {"a": 1}
    run(handler, case(path_params={"item_id": "a/b c"}, expected_status=[201]))
    assert seen["path"] == b"/items/a%2Fb%20c"


def test_no_body_when_send_body_false():
    seen = {}

    def handler(request):
        seen["body"] = request.content
        return httpx.Response(201)

    run(
        handler,
        case(id="p", endpoint="POST /items", path_params={}, body=None, expected_status=[201]),
    )
    assert seen["body"] == b""


def test_deletes_run_after_reads_and_writes_but_results_keep_plan_order():
    calls = []

    def handler(request):
        calls.append(request.method)
        return httpx.Response(200, json={"id": "a", "price": 1})

    cases = [
        case(id="d", endpoint="DELETE /items/{item_id}", expected_status=[200]),
        case(id="p", endpoint="POST /items", path_params={}, expected_status=[200]),
        case(id="g"),
    ]
    result = run(handler, *cases, config=RunConfig(concurrency=1))
    assert calls == ["GET", "POST", "DELETE"]
    assert [r.case.id for r in result.results] == ["d", "p", "g"]


def test_openapi_to_json_schema():
    assert to_json_schema({"type": "integer", "nullable": True}) == {"type": ["integer", "null"]}
    assert to_json_schema({"type": "number", "minimum": 0, "exclusiveMinimum": True}) == {
        "type": "number",
        "exclusiveMinimum": 0,
    }
    assert schema_errors(None, {"type": "string", "nullable": True}) == []
    errors = schema_errors(
        [1, 2, 3, 4, 5, 6, 7], {"type": "array", "items": {"type": "string"}}, limit=5
    )
    assert len(errors) == 6 and errors[-1] == "... and 2 more"
