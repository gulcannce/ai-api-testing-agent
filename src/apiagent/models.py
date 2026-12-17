"""Shared Pydantic models for every stage of the pipeline.

    ApiSpec (parser) -> TestPlan (agent) -> RunResult (runner) -> Report (reporter)

Everything an LLM produces (`TestPlan`, `RootCause`) is validated here before it is used,
and plan-level checks against the spec live in `agent/validation.py`.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator

JSON = Any

# --- Parsed specification ------------------------------------------------------------


class Parameter(BaseModel):
    name: str
    location: str = Field(description="path | query | header")
    required: bool = False
    schema_: dict[str, Any] = Field(default_factory=dict, alias="schema")

    model_config = {"populate_by_name": True}


class Endpoint(BaseModel):
    method: str
    path: str
    operation_id: str
    summary: str = ""
    parameters: list[Parameter] = Field(default_factory=list)
    request_body: dict[str, Any] | None = None
    request_body_required: bool = False
    responses: dict[str, dict[str, Any] | None] = Field(
        default_factory=dict, description="status code -> JSON schema (None when no body)"
    )
    requires_auth: bool = False
    sla_ms: int | None = None

    @property
    def key(self) -> str:
        return f"{self.method} {self.path}"

    def documented_statuses(self) -> list[int]:
        return sorted(int(code) for code in self.responses if code.isdigit())

    def success_statuses(self) -> list[int]:
        return [s for s in self.documented_statuses() if 200 <= s < 300] or [200]


class ApiSpec(BaseModel):
    title: str
    version: str
    base_url: str | None = None
    endpoints: list[Endpoint]

    def endpoint(self, key: str) -> Endpoint:
        for ep in self.endpoints:
            if ep.key == key:
                return ep
        raise KeyError(key)


# --- Test plan (LLM output) ------------------------------------------------------------


class Category(StrEnum):
    POSITIVE = "positive"
    NEGATIVE = "negative"
    AUTH = "auth"
    BOUNDARY = "boundary"
    FUZZ = "fuzz"


class AuthMode(StrEnum):
    DEFAULT = "default"  # the privileged token (API_TOKEN)
    LIMITED = "limited"  # a low-privilege token (API_TOKEN_LIMITED), for 403 checks
    NONE = "none"
    INVALID = "invalid"


class TestCase(BaseModel):
    __test__ = False  # not a pytest test class

    id: str = Field(description="Unique, e.g. createOrder-boundary-quantity-max-plus-1")
    endpoint: str = Field(description='Endpoint key exactly as given, e.g. "POST /orders"')
    category: Category
    title: str
    target: str | None = Field(default=None, description="Field or parameter under test, if any")
    path_params: dict[str, JSON] = Field(default_factory=dict)
    query: dict[str, JSON] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    body: JSON = Field(default=None, description="JSON body; omit for no body")
    send_body: bool = Field(default=False, description="True when `body` must be sent (even null)")
    auth: AuthMode = AuthMode.DEFAULT
    expected_status: list[int] = Field(description="Any of these status codes passes")
    rationale: str = Field(description="What defect this test would reveal")

    @field_validator("expected_status")
    @classmethod
    def _statuses(cls, v: list[int]) -> list[int]:
        if not v:
            raise ValueError("expected_status must list at least one status code")
        if bad := [s for s in v if not 100 <= s <= 599]:
            raise ValueError(f"invalid HTTP status codes: {bad}")
        return sorted(set(v))

    @field_validator("headers")
    @classmethod
    def _no_auth_header(cls, v: dict[str, str]) -> dict[str, str]:
        if any(k.lower() == "authorization" for k in v):
            raise ValueError(
                "set `auth`, not an Authorization header; tokens are injected by the runner"
            )
        return v


class TestPlan(BaseModel):
    __test__ = False

    cases: list[TestCase]


# --- Execution ---------------------------------------------------------------------------


class CheckName(StrEnum):
    STATUS = "status"
    LATENCY = "latency"
    SCHEMA = "schema"
    TRANSPORT = "transport"


class Check(BaseModel):
    name: CheckName
    passed: bool
    message: str = ""


class RecordedRequest(BaseModel):
    method: str
    url: str
    headers: dict[str, str]
    body: JSON = None


class RecordedResponse(BaseModel):
    status: int | None = None
    elapsed_ms: float
    headers: dict[str, str] = Field(default_factory=dict)
    body: JSON = None
    body_truncated: bool = False


class CaseResult(BaseModel):
    case: TestCase
    request: RecordedRequest | None = None
    response: RecordedResponse | None = None
    checks: list[Check] = Field(default_factory=list)
    skipped: str | None = Field(default=None, description="Reason the case was not executed")

    @property
    def passed(self) -> bool:
        return self.skipped is None and all(c.passed for c in self.checks)

    @property
    def outcome(self) -> str:
        return "skipped" if self.skipped else ("passed" if self.passed else "failed")

    @property
    def failed_checks(self) -> list[Check]:
        return [c for c in self.checks if not c.passed]


class RunResult(BaseModel):
    spec_title: str
    target: str
    results: list[CaseResult]
    duration_ms: float

    def count(self, outcome: str) -> int:
        return sum(1 for r in self.results if r.outcome == outcome)


# --- Root-cause analysis (LLM output) -------------------------------------------------


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class RootCause(BaseModel):
    title: str = Field(description="One-line defect title suitable for a bug tracker")
    severity: Severity
    symptom: str = Field(description="What the tests observed")
    probable_cause: str = Field(description="Most likely cause in the implementation")
    evidence: list[str] = Field(description="Facts from the failing requests that support it")
    suggested_fix: str
    confidence: float = Field(ge=0, le=1)


class FailureGroup(BaseModel):
    endpoint: str
    symptom_key: str
    case_ids: list[str]
    analysis: RootCause


class Report(BaseModel):
    run: RunResult
    groups: list[FailureGroup]
    analyzer: str
