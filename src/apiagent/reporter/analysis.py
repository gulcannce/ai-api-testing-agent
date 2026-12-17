"""Group failures by symptom and explain them.

Grouping is deterministic: failures on the same endpoint with the same symptom (e.g.
"accepted invalid input", "5xx", "slow") are one defect, not twenty. Each group is then
explained by the LLM analyzer, with this module's rule-based analysis as the offline mode
and as the fallback when a provider call fails.
"""

from __future__ import annotations

import statistics
from collections import defaultdict

from apiagent.models import (
    CaseResult,
    Category,
    CheckName,
    RootCause,
    Severity,
)

MAX_EXAMPLES = 4


def symptom_key(r: CaseResult) -> str:
    failed = {c.name for c in r.failed_checks}
    status = r.response.status if r.response else None
    expected = r.case.expected_status
    if CheckName.TRANSPORT in failed:
        return "transport-error"
    if CheckName.STATUS in failed and status is not None:
        if status >= 500:
            return "server-error-5xx"
        if 200 <= status < 300 and all(s in (401, 403) for s in expected):
            return "auth-bypass"
        if 200 <= status < 300 and all(400 <= s < 500 for s in expected):
            return "accepted-invalid-input"
        if status in (401, 403) and r.case.auth.value in ("default", "limited"):
            return "credentials-rejected"
        return f"unexpected-status-{status}"
    if CheckName.SCHEMA in failed:
        return "contract-violation"
    if CheckName.LATENCY in failed:
        return "slow-response"
    return "other"


def group_failures(results: list[CaseResult]) -> dict[tuple[str, str], list[CaseResult]]:
    groups: dict[tuple[str, str], list[CaseResult]] = defaultdict(list)
    for r in results:
        if r.outcome == "failed":
            groups[(r.case.endpoint, symptom_key(r))].append(r)
    return dict(groups)


def evidence_payload(endpoint: str, key: str, failures: list[CaseResult]) -> dict:
    """What the analyzer sees: redacted, truncated evidence, never tokens."""
    return {
        "endpoint": endpoint,
        "symptom": key,
        "failure_count": len(failures),
        "examples": [
            {
                "case": r.case.id,
                "category": r.case.category.value,
                "title": r.case.title,
                "rationale": r.case.rationale,
                "request": r.request.model_dump(mode="json") if r.request else None,
                "response": {
                    "status": r.response.status,
                    "elapsed_ms": r.response.elapsed_ms,
                    "body": r.response.body,
                }
                if r.response
                else None,
                "failed_checks": [c.message for c in r.failed_checks],
            }
            for r in failures[:MAX_EXAMPLES]
        ],
    }


def _fields(failures: list[CaseResult]) -> list[str]:
    """Fields or parameters probed by the failing cases."""
    return sorted({r.case.target for r in failures if r.case.target})


def rule_based_root_cause(endpoint: str, key: str, failures: list[CaseResult]) -> RootCause:
    first = failures[0]
    observed = sorted({r.response.status for r in failures if r.response and r.response.status})
    ids = [r.case.id for r in failures[:MAX_EXAMPLES]]
    evidence = [
        f"{r.case.id}: {'; '.join(c.message for c in r.failed_checks)}"
        for r in failures[:MAX_EXAMPLES]
    ]
    fields = _fields(failures)

    if key == "accepted-invalid-input":
        where = f" on {', '.join(fields)}" if fields else ""
        return RootCause(
            title=f"{endpoint} accepts input the contract forbids{where}",
            severity=Severity.HIGH,
            symptom=f"{len(failures)} invalid request(s) were accepted with {observed} instead of a 4xx.",
            probable_cause=(
                "Request validation does not enforce the constraints declared in the OpenAPI "
                f"contract{where} (e.g. minimum/maximum or length limits missing from the "
                "request model), so out-of-range values reach business logic."
            ),
            evidence=evidence,
            suggested_fix=(
                "Add the contract's constraints to the request model or validator and return "
                "422/400 for violations; add these cases as regression tests."
            ),
            confidence=0.85 if fields else 0.6,
        )
    if key == "server-error-5xx":
        not_found = any(404 in r.case.expected_status for r in failures)
        cause = (
            "A lookup of a missing resource raises an exception (e.g. KeyError / "
            "NoResultFound) that is not translated into 404, so the framework returns 500."
            if not_found
            else "An unhandled exception escapes the handler for some inputs."
        )
        return RootCause(
            title=f"{endpoint} returns {observed} instead of a client error",
            severity=Severity.HIGH,
            symptom=f"{len(failures)} request(s) produced a server error; expected {first.case.expected_status}.",
            probable_cause=cause,
            evidence=evidence,
            suggested_fix=(
                "Check for the missing resource explicitly and raise a 404 (or map the "
                "exception to 404 in an error handler); never let lookups fail with 500."
                if not_found
                else "Validate input before use and add an error handler that maps domain errors to 4xx."
            ),
            confidence=0.8 if not_found else 0.55,
        )
    if key == "auth-bypass":
        return RootCause(
            title=f"{endpoint} serves requests that should be unauthorised",
            severity=Severity.CRITICAL,
            symptom=f"Requests without valid credentials or role received {observed}.",
            probable_cause="The authentication or role check is missing or not applied to this route.",
            evidence=evidence,
            suggested_fix="Apply the auth dependency/middleware to the route and add a role check where 403 is documented.",
            confidence=0.9,
        )
    if key == "slow-response":
        times = [r.response.elapsed_ms for r in failures if r.response]
        limit = first.failed_checks[0].message.split("limit ")[-1].rstrip(")")
        return RootCause(
            title=f"{endpoint} exceeds its {limit} latency budget",
            severity=Severity.MEDIUM,
            symptom=(
                f"{len(failures)} request(s) were slow: median {statistics.median(times):.0f} ms, "
                f"max {max(times):.0f} ms (limit {limit})."
            ),
            probable_cause=(
                "Latency is consistently above budget regardless of input, which points to a "
                "fixed cost in the handler such as an unindexed scan, a blocking call or an "
                "artificial delay, rather than payload size."
            ),
            evidence=evidence,
            suggested_fix="Profile the handler; add an index or cache for the query and remove blocking calls from the request path.",
            confidence=0.65,
        )
    if key == "contract-violation":
        return RootCause(
            title=f"{endpoint} response does not match the documented schema",
            severity=Severity.MEDIUM,
            symptom=f"{len(failures)} response(s) violated the response schema.",
            probable_cause="The implementation and the OpenAPI contract have drifted (renamed, missing or mistyped fields).",
            evidence=evidence,
            suggested_fix="Generate the response model from the contract (or vice versa) and add a contract test to CI.",
            confidence=0.7,
        )
    if key == "credentials-rejected":
        return RootCause(
            title=f"{endpoint} rejected the configured credentials ({', '.join(map(str, observed))})",
            severity=Severity.HIGH,
            symptom=f"{len(failures)} request(s) sent with the configured token were refused.",
            probable_cause=(
                "The token is missing, expired or lacks the required role, so these results say "
                "nothing about the endpoint itself. If the token is valid, the auth check is "
                "rejecting legitimate users."
            ),
            evidence=evidence,
            suggested_fix="Set a valid API_TOKEN (and API_TOKEN_LIMITED for 403 checks) and re-run.",
            confidence=0.75,
        )
    if key == "transport-error":
        return RootCause(
            title=f"{endpoint} could not be reached",
            severity=Severity.HIGH,
            symptom=f"{len(failures)} request(s) failed at the transport level.",
            probable_cause="The server is down, unreachable, or timing out before responding.",
            evidence=evidence,
            suggested_fix="Check the base URL and that the service is running; raise --timeout if the endpoint is legitimately slow.",
            confidence=0.5,
        )
    return RootCause(
        title=f"{endpoint}: unexpected responses ({', '.join(map(str, observed)) or 'n/a'})",
        severity=Severity.MEDIUM if first.case.category != Category.AUTH else Severity.HIGH,
        symptom=f"{len(failures)} request(s) returned a status the contract does not allow for them.",
        probable_cause="Status-code mapping differs from the contract for these inputs.",
        evidence=evidence + [f"cases: {', '.join(ids)}"],
        suggested_fix="Align the handler's error mapping with the documented responses, or update the contract if it is wrong.",
        confidence=0.4,
    )
