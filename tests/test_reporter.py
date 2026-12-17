from __future__ import annotations

import json

import pytest

from apiagent.llm import BaseLLMClient, LLMError, MockLLMClient
from apiagent.models import (
    CaseResult,
    Check,
    CheckName,
    RecordedRequest,
    RecordedResponse,
    Report,
    RootCause,
    Severity,
    TestCase,
)
from apiagent.reporter import analyze, to_json, to_markdown, write_report
from apiagent.reporter.analysis import (
    evidence_payload,
    group_failures,
    rule_based_root_cause,
    symptom_key,
)


def result(
    expected,
    status,
    failed=(CheckName.STATUS,),
    elapsed=10.0,
    endpoint="POST /orders",
    case_id="c",
    target=None,
    category="negative",
):
    checks = [
        Check(name=n, passed=n not in failed, message=f"{n.value} message (limit 500 ms)")
        for n in CheckName
        if n is not CheckName.TRANSPORT or n in failed
    ]
    return CaseResult(
        case=TestCase(
            id=case_id,
            endpoint=endpoint,
            category=category,
            title="t",
            target=target,
            expected_status=expected,
            rationale="r",
        ),
        request=RecordedRequest(
            method="POST", url="http://x/orders", headers={"Authorization": "Bearer ***"}
        ),
        response=RecordedResponse(status=status, elapsed_ms=elapsed, body={"detail": "x"}),
        checks=checks,
    )


@pytest.mark.parametrize(
    ("expected", "status", "failed", "key"),
    [
        ([422], 201, (CheckName.STATUS,), "accepted-invalid-input"),
        ([404], 500, (CheckName.STATUS,), "server-error-5xx"),
        ([401], 200, (CheckName.STATUS,), "auth-bypass"),
        ([200], 404, (CheckName.STATUS,), "unexpected-status-404"),
        ([200], 200, (CheckName.SCHEMA,), "contract-violation"),
        ([200], 200, (CheckName.LATENCY,), "slow-response"),
        ([200], None, (CheckName.TRANSPORT,), "transport-error"),
        ([200], 401, (CheckName.STATUS,), "credentials-rejected"),
    ],
)
def test_symptom_classification(expected, status, failed, key):
    assert symptom_key(result(expected, status, failed)) == key


def test_status_takes_priority_over_schema():
    assert (
        symptom_key(result([422], 201, (CheckName.STATUS, CheckName.SCHEMA)))
        == "accepted-invalid-input"
    )


def test_grouping_by_endpoint_and_symptom():
    rs = [
        result([422], 201, case_id="a"),
        result([422], 201, case_id="b"),
        result([404], 500, case_id="c"),
        result([422], 201, case_id="d", endpoint="PUT /x"),
        result([200], 200, failed=(), case_id="ok"),
    ]
    groups = group_failures(rs)
    assert {k: [r.case.id for r in v] for k, v in groups.items()} == {
        ("POST /orders", "accepted-invalid-input"): ["a", "b"],
        ("POST /orders", "server-error-5xx"): ["c"],
        ("PUT /x", "accepted-invalid-input"): ["d"],
    }


def test_rule_based_analysis_names_the_fields():
    rs = [result([422], 201, case_id=f"q{i}", target="quantity") for i in range(3)]
    rc = rule_based_root_cause("POST /orders", "accepted-invalid-input", rs)
    assert rc.severity is Severity.HIGH
    assert "quantity" in rc.title and rc.confidence > 0.8
    assert len(rc.evidence) == 3


def test_not_found_5xx_explains_missing_404():
    rc = rule_based_root_cause("GET /b/{id}", "server-error-5xx", [result([404], 500)])
    assert "404" in rc.suggested_fix and "KeyError" in rc.probable_cause


def test_slow_response_reports_median_and_limit():
    rs = [result([200], 200, (CheckName.LATENCY,), elapsed=e) for e in (1200, 1300, 1250)]
    rc = rule_based_root_cause("GET /s", "slow-response", rs)
    assert "median 1250 ms" in rc.symptom and "500 ms" in rc.title


def test_auth_bypass_is_critical():
    assert (
        rule_based_root_cause("GET /a", "auth-bypass", [result([401], 200)]).severity
        is Severity.CRITICAL
    )


def test_evidence_payload_is_capped_and_redacted():
    rs = [result([422], 201, case_id=str(i)) for i in range(10)]
    payload = evidence_payload("POST /orders", "accepted-invalid-input", rs)
    assert payload["failure_count"] == 10 and len(payload["examples"]) == 4
    assert payload["examples"][0]["request"]["headers"]["Authorization"] == "Bearer ***"


class FakeAnalyst(BaseLLMClient):
    provider = "fake"

    def __init__(self, error=None):
        super().__init__("f1")
        self.error, self.prompts = error, []

    def generate_structured(self, *, system, prompt, schema):
        assert schema is RootCause
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return RootCause(
            title="LLM title",
            severity="low",
            symptom="s",
            probable_cause="p",
            evidence=["e"],
            suggested_fix="f",
            confidence=0.5,
        )


def _run(*results):
    from apiagent.models import RunResult

    return RunResult(spec_title="T", target="x", results=list(results), duration_ms=1)


def test_llm_analysis_is_used():
    client = FakeAnalyst()
    report = analyze(_run(result([422], 201)), client)
    assert report.groups[0].analysis.title == "LLM title"
    assert report.analyzer == "fake/f1"
    assert "<failure_group>" in client.prompts[0]


def test_llm_failure_falls_back_to_rules():
    report = analyze(_run(result([422], 201)), FakeAnalyst(error=LLMError("down")))
    assert "accepts input" in report.groups[0].analysis.title
    assert "1 group(s) fell back to rules" in report.analyzer


def test_mock_client_uses_rules_directly():
    assert analyze(_run(result([422], 201)), MockLLMClient()).analyzer == "rule-based"


def test_groups_sorted_by_severity():
    report = analyze(
        _run(
            result([200], 200, (CheckName.LATENCY,), case_id="slow"),
            result([401], 200, case_id="bypass"),
        )
    )
    assert [g.symptom_key for g in report.groups] == ["auth-bypass", "slow-response"]


def test_markdown_and_json(demo_run, tmp_path):
    report = analyze(demo_run)
    md = to_markdown(report)
    for part in (
        "# API test report: Bookstore Demo API",
        "| **Defects found** | **3** |",
        "## Defects",
        "## Coverage by endpoint",
        "## Failed cases",
        "## All cases",
    ):
        assert part in md
    assert "demo-admin-token" not in md and "demo-user-token" not in md
    assert Report.model_validate(json.loads(to_json(report))) == report
    paths = write_report(report, tmp_path / "r")
    assert [p.name for p in paths] == ["report.md", "report.json"]
    assert "demo-admin-token" not in paths[1].read_text()


def test_markdown_without_failures():
    md = to_markdown(analyze(_run(result([200], 200, failed=()))))
    assert "## Defects" not in md and "| **Defects found** | **0** |" in md


@pytest.mark.parametrize(
    ("key", "expected", "status", "failed", "needle"),
    [
        ("contract-violation", [200], 200, (CheckName.SCHEMA,), "drifted"),
        ("transport-error", [200], None, (CheckName.TRANSPORT,), "unreachable"),
        ("unexpected-status-404", [200], 404, (CheckName.STATUS,), "error mapping"),
        ("credentials-rejected", [200], 401, (CheckName.STATUS,), "API_TOKEN"),
    ],
)
def test_every_symptom_has_an_explanation(key, expected, status, failed, needle):
    rc = rule_based_root_cause("GET /x", key, [result(expected, status, failed)])
    assert needle in rc.probable_cause + rc.suggested_fix
    assert 0 < rc.confidence <= 1
