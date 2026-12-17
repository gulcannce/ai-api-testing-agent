"""Executes a test plan with httpx and checks status code, latency and response schema.

Cases run in phases (reads, then writes, then deletes) so a DELETE cannot remove data that
another case still needs; within a phase they run concurrently. Tokens are injected here
and redacted from everything that is recorded.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from apiagent.models import (
    ApiSpec,
    AuthMode,
    CaseResult,
    Check,
    CheckName,
    RecordedRequest,
    RecordedResponse,
    RunResult,
    TestCase,
    TestPlan,
)
from apiagent.runner.jsonschema_compat import schema_errors

PHASES = (("GET", "HEAD", "OPTIONS"), ("POST", "PUT", "PATCH"), ("DELETE",))
INVALID_TOKEN = "invalid-token-for-negative-testing"
REDACTED = "Bearer ***"
MAX_BODY_CHARS = 4000
KEPT_RESPONSE_HEADERS = ("content-type", "content-length", "location", "www-authenticate")


@dataclass(frozen=True)
class Credentials:
    token: str | None = None
    limited_token: str | None = None


@dataclass(frozen=True)
class RunConfig:
    sla_ms: int = 1000
    timeout_s: float = 10.0
    concurrency: int = 5


def _phase(method: str) -> int:
    for i, methods in enumerate(PHASES):
        if method in methods:
            return i
    return len(PHASES)


def _path(template: str, params: dict[str, Any]) -> str:
    out = template
    for name, value in params.items():
        out = out.replace("{" + name + "}", quote(str(value), safe=""))
    return out


def _query(params: dict[str, Any]) -> dict[str, str]:
    def fmt(v: Any) -> str:
        if isinstance(v, bool):
            return str(v).lower()
        if isinstance(v, (dict, list)):
            return json.dumps(v)
        return str(v)

    return {k: fmt(v) for k, v in params.items()}


def _parse_body(response: httpx.Response) -> tuple[Any, bool]:
    """Returns (full body, is_json). Truncation happens only when the body is recorded."""
    text = response.text
    if "json" in response.headers.get("content-type", "") and text:
        try:
            return response.json(), True
        except ValueError:
            pass
    return (text or None), False


def _for_record(body: Any) -> tuple[Any, bool]:
    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    if len(text) <= MAX_BODY_CHARS:
        return body, False
    return text[:MAX_BODY_CHARS], True


async def _run_case(
    client: httpx.AsyncClient, spec: ApiSpec, case: TestCase, creds: Credentials, cfg: RunConfig
) -> CaseResult:
    ep = spec.endpoint(case.endpoint)
    headers = dict(case.headers)
    token = {
        AuthMode.DEFAULT: creds.token,
        AuthMode.LIMITED: creds.limited_token,
        AuthMode.INVALID: INVALID_TOKEN,
        AuthMode.NONE: None,
    }[case.auth]
    if case.auth == AuthMode.LIMITED and not creds.limited_token:
        return CaseResult(
            case=case, skipped="no low-privilege token configured (API_TOKEN_LIMITED)"
        )
    if token:
        headers["Authorization"] = f"Bearer {token}"

    url = _path(ep.path, case.path_params)
    recorded = RecordedRequest(
        method=ep.method,
        url=str(client.base_url.join(url).copy_merge_params(_query(case.query))),
        headers={k: (REDACTED if k.lower() == "authorization" else v) for k, v in headers.items()},
        body=case.body if case.send_body else None,
    )
    kwargs: dict[str, Any] = {"params": _query(case.query), "headers": headers}
    if case.send_body:
        kwargs["json"] = case.body

    start = time.perf_counter()
    try:
        response = await client.request(ep.method, url, **kwargs)
    except httpx.HTTPError as exc:
        elapsed = (time.perf_counter() - start) * 1000
        return CaseResult(
            case=case,
            request=recorded,
            response=RecordedResponse(elapsed_ms=round(elapsed, 1)),
            checks=[
                Check(
                    name=CheckName.TRANSPORT, passed=False, message=f"{type(exc).__name__}: {exc}"
                )
            ],
        )
    elapsed = (time.perf_counter() - start) * 1000
    body, is_json = _parse_body(response)

    checks = [
        Check(
            name=CheckName.STATUS,
            passed=response.status_code in case.expected_status,
            message=f"expected {' or '.join(map(str, case.expected_status))}, got {response.status_code}",
        )
    ]
    sla = ep.sla_ms or cfg.sla_ms
    checks.append(
        Check(
            name=CheckName.LATENCY,
            passed=elapsed <= sla,
            message=f"{elapsed:.0f} ms (limit {sla} ms)",
        )
    )
    schema = ep.responses.get(str(response.status_code))
    if schema:
        if not is_json:
            checks.append(
                Check(name=CheckName.SCHEMA, passed=False, message="response is not JSON")
            )
        else:
            errors = schema_errors(body, schema)
            checks.append(
                Check(
                    name=CheckName.SCHEMA,
                    passed=not errors,
                    message="; ".join(errors)
                    if errors
                    else f"matches {response.status_code} schema",
                )
            )

    recorded_body, truncated = _for_record(body)
    return CaseResult(
        case=case,
        request=recorded,
        response=RecordedResponse(
            status=response.status_code,
            elapsed_ms=round(elapsed, 1),
            headers={
                k: v for k, v in response.headers.items() if k.lower() in KEPT_RESPONSE_HEADERS
            },
            body=recorded_body,
            body_truncated=truncated,
        ),
        checks=checks,
    )


async def run_plan_async(
    spec: ApiSpec,
    plan: TestPlan,
    *,
    base_url: str = "http://testserver",
    transport: httpx.AsyncBaseTransport | None = None,
    creds: Credentials | None = None,
    config: RunConfig | None = None,
) -> RunResult:
    creds = creds or Credentials()
    config = config or RunConfig()
    start = time.perf_counter()
    semaphore = asyncio.Semaphore(max(1, config.concurrency))
    order = {c.id: i for i, c in enumerate(plan.cases)}
    results: list[CaseResult] = []

    async with httpx.AsyncClient(
        base_url=base_url, transport=transport, timeout=config.timeout_s, follow_redirects=False
    ) as client:

        async def guarded(case: TestCase) -> CaseResult:
            async with semaphore:
                return await _run_case(client, spec, case, creds, config)

        phases: dict[int, list[TestCase]] = {}
        for case in plan.cases:
            phases.setdefault(_phase(spec.endpoint(case.endpoint).method), []).append(case)
        for phase in sorted(phases):
            results += await asyncio.gather(*(guarded(c) for c in phases[phase]))

    results.sort(key=lambda r: order[r.case.id])
    return RunResult(
        spec_title=spec.title,
        target=base_url if transport is None else f"in-process app ({base_url})",
        results=results,
        duration_ms=round((time.perf_counter() - start) * 1000, 1),
    )


def run_plan(spec: ApiSpec, plan: TestPlan, **kwargs: Any) -> RunResult:
    return asyncio.run(run_plan_async(spec, plan, **kwargs))
