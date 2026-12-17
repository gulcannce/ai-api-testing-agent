"""Root-cause analysis per failure group: LLM when available, rules as fallback."""

from __future__ import annotations

from apiagent.agent.prompts import ANALYZER_SYSTEM, analyzer_prompt
from apiagent.llm import BaseLLMClient, LLMError
from apiagent.models import FailureGroup, Report, RootCause, RunResult
from apiagent.reporter.analysis import evidence_payload, group_failures, rule_based_root_cause

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def analyze(run: RunResult, client: BaseLLMClient | None = None) -> Report:
    """Explain each failure group. With no client, or the offline mock, rules are used."""
    if client is not None and client.provider == "mock":
        client = None
    groups: list[FailureGroup] = []
    fallbacks = 0
    for (endpoint, key), failures in group_failures(run.results).items():
        analysis: RootCause | None = None
        if client is not None:
            try:
                analysis = client.generate_structured(
                    system=ANALYZER_SYSTEM,
                    prompt=analyzer_prompt(evidence_payload(endpoint, key, failures)),
                    schema=RootCause,
                )
            except LLMError:
                fallbacks += 1
        if analysis is None:
            analysis = rule_based_root_cause(endpoint, key, failures)
        groups.append(
            FailureGroup(
                endpoint=endpoint,
                symptom_key=key,
                case_ids=[r.case.id for r in failures],
                analysis=analysis,
            )
        )
    groups.sort(
        key=lambda g: (SEVERITY_ORDER[g.analysis.severity.value], g.endpoint, g.symptom_key)
    )
    label = "rule-based" if client is None else f"{client.provider}/{client.model}"
    if fallbacks:
        label += f" ({fallbacks} group(s) fell back to rules after provider errors)"
    return Report(run=run, groups=groups, analyzer=label)
