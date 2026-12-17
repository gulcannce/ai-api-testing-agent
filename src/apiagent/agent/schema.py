"""The plan schema sent to LLMs.

Structured-output modes (Anthropic strict schemas in particular) do not allow free-form
JSON values, so request data travels as JSON-encoded strings and is decoded and validated
here before it becomes a `TestCase`.
"""

from __future__ import annotations

import json

from pydantic import BaseModel, Field

from apiagent.models import AuthMode, Category, TestCase


class PlannedCase(BaseModel):
    id: str
    endpoint: str
    category: Category
    title: str
    target: str | None = Field(description="Field or parameter under test, or null")
    path_params_json: str = Field(description='JSON object as a string, e.g. "{\\"id\\": 1}"')
    query_json: str = Field(description="JSON object as a string")
    headers_json: str = Field(description="JSON object of string values, as a string")
    body_json: str | None = Field(description="JSON body as a string, or null for no body")
    auth: AuthMode
    expected_status: list[int]
    rationale: str


class PlannedCases(BaseModel):
    cases: list[PlannedCase]


class DecodeError(ValueError):
    pass


def _object(raw: str, field: str, case_id: str) -> dict:
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        raise DecodeError(f"{case_id}: {field} is not valid JSON ({exc.msg})") from exc
    if not isinstance(value, dict):
        raise DecodeError(f"{case_id}: {field} must encode a JSON object")
    return value


def to_test_case(p: PlannedCase) -> TestCase:
    body, send = None, p.body_json is not None
    if send:
        try:
            body = json.loads(p.body_json)
        except json.JSONDecodeError as exc:
            raise DecodeError(f"{p.id}: body_json is not valid JSON ({exc.msg})") from exc
    headers = _object(p.headers_json, "headers_json", p.id)
    return TestCase(
        id=p.id,
        endpoint=p.endpoint,
        category=p.category,
        title=p.title,
        target=p.target,
        path_params=_object(p.path_params_json, "path_params_json", p.id),
        query=_object(p.query_json, "query_json", p.id),
        headers={str(k): str(v) for k, v in headers.items()},
        body=body,
        send_body=send,
        auth=p.auth,
        expected_status=p.expected_status,
        rationale=p.rationale,
    )


def from_test_case(c: TestCase) -> PlannedCase:
    return PlannedCase(
        id=c.id,
        endpoint=c.endpoint,
        category=c.category,
        title=c.title,
        target=c.target,
        path_params_json=json.dumps(c.path_params),
        query_json=json.dumps(c.query),
        headers_json=json.dumps(c.headers),
        body_json=json.dumps(c.body) if c.send_body else None,
        auth=c.auth,
        expected_status=c.expected_status,
        rationale=c.rationale,
    )
