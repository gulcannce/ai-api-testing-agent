"""Rule-based test design: the offline planner behind `--mock`, and the reference the LLM
planner is compared against. Every case is derived from the contract, nothing is random."""

from __future__ import annotations

import re
from typing import Any

from apiagent.agent.values import boundaries, example_for, string_of_length, wrong_type_value
from apiagent.models import AuthMode, Category, Endpoint, TestCase

NONEXISTENT_ID = 999999
FUZZ_STRINGS = {
    "sql-injection": "' OR '1'='1' --",
    "script-tag": "<script>alert(1)</script>",
    "unicode": "Zażółć gęślą jaźń 🚀 中文",
}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def validation_statuses(ep: Endpoint) -> list[int]:
    documented = [s for s in ep.documented_statuses() if s in (400, 422)]
    return documented or [400, 422]


def rejection_statuses(ep: Endpoint) -> list[int]:
    """Clean client-error responses (excluding auth), used for fuzzing."""
    documented = [s for s in ep.documented_statuses() if 400 <= s < 500 and s not in (401, 403)]
    return sorted(set(documented) | set(validation_statuses(ep)))


class _Builder:
    def __init__(self, ep: Endpoint) -> None:
        self.ep = ep
        self.cases: list[TestCase] = []
        self.path = {p.name: example_for(p.schema_) for p in ep.parameters if p.location == "path"}
        self.query = {
            p.name: example_for(p.schema_)
            for p in ep.parameters
            if p.location == "query" and p.required
        }
        self.body = example_for(ep.request_body) if ep.request_body is not None else None

    def add(
        self,
        category: Category,
        slug: str,
        title: str,
        expected: list[int],
        rationale: str,
        *,
        path=None,
        query=None,
        body: Any = ...,
        auth=AuthMode.DEFAULT,
        target: str | None = None,
    ) -> None:
        if body is ...:  # default: the valid body, when the endpoint has one
            send_body, value = self.ep.request_body is not None, self.body
        else:  # explicit body; None means "send no body at all"
            send_body, value = body is not None, body
        self.cases.append(
            TestCase(
                id=f"{self.ep.operation_id}-{category.value}-{_slug(slug)}",
                endpoint=self.ep.key,
                category=category,
                title=title,
                target=target,
                path_params=self.path if path is None else path,
                query=self.query if query is None else query,
                body=value if send_body else None,
                send_body=send_body,
                auth=auth,
                expected_status=expected,
                rationale=rationale,
            )
        )


def plan_endpoint(ep: Endpoint) -> list[TestCase]:
    b = _Builder(ep)
    ok = ep.success_statuses()
    invalid = validation_statuses(ep)
    destructive = ep.method == "DELETE"

    # Positive
    b.add(
        Category.POSITIVE,
        "happy-path",
        f"{ep.key} succeeds with a valid request",
        ok,
        "The documented happy path must work and match the response schema.",
    )

    # Authentication / authorisation
    if ep.requires_auth:
        b.add(
            Category.AUTH,
            "no-token",
            "Request without a token is rejected",
            [401],
            "Endpoints that require authentication must not serve anonymous clients.",
            auth=AuthMode.NONE,
        )
        b.add(
            Category.AUTH,
            "invalid-token",
            "Request with an invalid token is rejected",
            [401],
            "Forged or expired tokens must be rejected.",
            auth=AuthMode.INVALID,
        )
        if 403 in ep.documented_statuses():
            b.add(
                Category.AUTH,
                "insufficient-role",
                "Low-privilege token is forbidden",
                [403],
                "Role checks must stop authenticated users without the required permission.",
                auth=AuthMode.LIMITED,
            )

    # Negative: path parameters
    for p in (p for p in ep.parameters if p.location == "path"):
        if 404 in ep.documented_statuses():
            b.add(
                Category.NEGATIVE,
                f"{p.name}-not-found",
                f"Unknown {p.name} returns 404",
                [404],
                "Lookups of missing resources must return 404, not 500 or 200.",
                path={**b.path, p.name: NONEXISTENT_ID},
                target=p.name,
            )
        wrong = wrong_type_value(p.schema_)
        if wrong is not None and not isinstance(wrong, int):
            b.add(
                Category.NEGATIVE,
                f"{p.name}-wrong-type",
                f"Non-{p.schema_.get('type')} {p.name} is rejected",
                invalid,
                "Malformed identifiers must be rejected before reaching business logic.",
                path={**b.path, p.name: wrong},
                target=p.name,
            )

    # Negative: required query parameters
    for p in (p for p in ep.parameters if p.location == "query" and p.required):
        b.add(
            Category.NEGATIVE,
            f"missing-{p.name}",
            f"Missing required query parameter {p.name}",
            invalid,
            "Required parameters must be enforced.",
            query={k: v for k, v in b.query.items() if k != p.name},
            target=p.name,
        )

    # Negative: request body
    schema = ep.request_body
    if schema is not None:
        props = schema.get("properties") or {}
        if ep.request_body_required:
            b.add(
                Category.NEGATIVE,
                "empty-body",
                "Request without a body is rejected",
                invalid,
                "A required body must not be optional in practice.",
                body=None,
            )
        for field in schema.get("required") or []:
            body = {k: v for k, v in b.body.items() if k != field}
            b.add(
                Category.NEGATIVE,
                f"missing-{field}",
                f"Missing required field {field}",
                invalid,
                f"`{field}` is required by the contract.",
                body=body,
                target=field,
            )
        for field, sub in props.items():
            wrong = wrong_type_value(sub)
            if wrong is not None:
                b.add(
                    Category.NEGATIVE,
                    f"{field}-wrong-type",
                    f"Wrong type for {field}",
                    invalid,
                    "Type coercion bugs let invalid data into storage.",
                    body={**b.body, field: wrong},
                    target=field,
                )
            if sub.get("enum"):
                b.add(
                    Category.NEGATIVE,
                    f"{field}-not-in-enum",
                    f"Value outside the enum for {field}",
                    invalid,
                    "Only documented values may be accepted.",
                    body={**b.body, field: "__not_a_valid_value__"},
                    target=field,
                )
        if schema.get("additionalProperties") is False:
            b.add(
                Category.NEGATIVE,
                "unknown-field",
                "Unknown field is rejected",
                invalid,
                "additionalProperties: false must be enforced (mass-assignment protection).",
                body={**b.body, "is_admin": True},
            )

    # Boundary values: parameters and body fields
    for p in ep.parameters:
        if p.location not in ("path", "query"):
            continue
        for label, value, valid in boundaries(p.schema_, example_for(p.schema_)):
            if valid and destructive:
                continue  # never delete real data just to probe a limit
            where = "path" if p.location == "path" else "query"
            values = {**(b.path if where == "path" else b.query), p.name: value}
            rejected = invalid
            if where == "path" and 404 in ep.documented_statuses():
                rejected = sorted({*invalid, 404})  # an out-of-range id cannot exist either
            b.add(
                Category.BOUNDARY,
                f"{p.name}-{label}",
                f"{p.name} at {label} ({value!r:.40})",
                ok if valid else rejected,
                "Off-by-one errors live exactly at documented limits.",
                target=p.name,
                **{where: values},
            )
    if schema is not None:
        for field, sub in (schema.get("properties") or {}).items():
            for label, value, valid in boundaries(sub, b.body.get(field)):
                b.add(
                    Category.BOUNDARY,
                    f"{field}-{label}",
                    f"{field} at {label} ({value!r:.40})",
                    ok if valid else invalid,
                    "Off-by-one errors live exactly at documented limits.",
                    body={**b.body, field: value},
                    target=field,
                )

    # Fuzzing: malformed shapes and hostile values must be rejected cleanly (never 5xx)
    if schema is not None:
        rejected = rejection_statuses(ep)
        for label, body in (
            ("array-body", [b.body]),
            ("string-body", "not json object"),
            ("empty-object", {}),
        ):
            b.add(
                Category.FUZZ,
                label,
                f"Malformed body: {label}",
                rejected,
                "Unexpected JSON shapes must produce a 4xx, not a crash.",
                body=body,
            )
        for field, sub in (schema.get("properties") or {}).items():
            t = sub.get("type")
            if t == "integer":
                b.add(
                    Category.FUZZ,
                    f"{field}-int-overflow",
                    f"{field} = 2^63 (integer overflow)",
                    rejected + ([] if "maximum" in sub else ok),
                    "Values beyond 64-bit range break storage and arithmetic.",
                    body={**b.body, field: 2**63},
                    target=field,
                )
                b.add(
                    Category.FUZZ,
                    f"{field}-negative",
                    f"{field} = -1",
                    rejected + ([] if "minimum" in sub and sub["minimum"] >= 0 else ok),
                    "Negative quantities and ids are a classic business-logic hole.",
                    body={**b.body, field: -1},
                    target=field,
                )
            elif t == "string":
                for label, value in FUZZ_STRINGS.items():
                    fits = len(value) <= sub.get("maxLength", 10**9) and len(value) >= sub.get(
                        "minLength", 0
                    )
                    b.add(
                        Category.FUZZ,
                        f"{field}-{label}",
                        f"{field} contains {label} payload",
                        sorted(set(rejected + (ok if fits else []))),
                        "Hostile strings must be stored or rejected, never executed or crash the server.",
                        body={**b.body, field: value},
                        target=field,
                    )
                b.add(
                    Category.FUZZ,
                    f"{field}-10k-chars",
                    f"{field} with 10,000 characters",
                    rejected if "maxLength" in sub else sorted(set(rejected + ok)),
                    "Unbounded strings cause storage and memory issues.",
                    body={**b.body, field: string_of_length(10_000)},
                    target=field,
                )
    return b.cases
