"""Provider layer tests. Real SDKs are replaced by small fakes: no network, no key."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from apiagent.agent.prompts import planner_prompt
from apiagent.agent.schema import PlannedCases
from apiagent.llm import LLMError, MockLLMClient, get_client
from apiagent.llm.anthropic_client import AnthropicClient
from apiagent.llm.openai_client import OpenAIClient
from apiagent.models import RootCause


def test_default_provider_is_mock(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert isinstance(get_client(), MockLLMClient)


def test_env_and_explicit_provider(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", " MOCK ")
    assert get_client().provider == "mock"
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    assert get_client("mock").provider == "mock"


def test_unknown_provider():
    with pytest.raises(LLMError, match="Unknown LLM_PROVIDER 'gemini'"):
        get_client("gemini")


@pytest.mark.parametrize(
    ("name", "env", "cls"),
    [
        ("anthropic", "ANTHROPIC_API_KEY", AnthropicClient),
        ("openai", "OPENAI_API_KEY", OpenAIClient),
    ],
)
def test_factory_builds_sdk_clients(name, env, cls, monkeypatch):
    pytest.importorskip(name)
    monkeypatch.setenv(env, "test-key-not-used")
    client = get_client(name, model="m")
    assert isinstance(client, cls) and client.model == "m"


def test_mock_plans_through_the_llm_schema(spec):
    from apiagent.agent.planner import endpoint_payload

    ep = spec.endpoint("POST /orders")
    out = MockLLMClient().generate_structured(
        system="", prompt=planner_prompt(endpoint_payload(ep)), schema=PlannedCases
    )
    assert all(isinstance(c.body_json, str) or c.body_json is None for c in out.cases)
    assert out == MockLLMClient().generate_structured(
        system="", prompt=planner_prompt(endpoint_payload(ep)), schema=PlannedCases
    )


def test_mock_rejects_other_schemas_and_bad_prompts():
    with pytest.raises(LLMError, match="no <endpoint> block"):
        MockLLMClient().generate_structured(system="", prompt="hi", schema=PlannedCases)
    with pytest.raises(LLMError, match="cannot produce RootCause"):
        MockLLMClient().generate_structured(system="", prompt="hi", schema=RootCause)


ROOT_CAUSE = RootCause(
    title="t",
    severity="low",
    symptom="s",
    probable_cause="p",
    evidence=[],
    suggested_fix="f",
    confidence=0.1,
)


class FakeMessages:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response, error, []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


def _anthropic(response=None, error=None):
    messages = FakeMessages(response, error)
    return AnthropicClient(
        model="claude-opus-5-5", client=SimpleNamespace(messages=messages)
    ), messages


def test_anthropic_parse():
    client, messages = _anthropic(SimpleNamespace(stop_reason="end_turn", parsed_output=ROOT_CAUSE))
    assert client.generate_structured(system="sys", prompt="p", schema=RootCause) == ROOT_CAUSE
    assert messages.calls[0]["output_format"] is RootCause and messages.calls[0]["system"] == "sys"


@pytest.mark.parametrize(("stop", "msg"), [("refusal", "declined"), ("max_tokens", "truncated")])
def test_anthropic_stop_reasons(stop, msg):
    client, _ = _anthropic(SimpleNamespace(stop_reason=stop, parsed_output=None))
    with pytest.raises(LLMError, match=msg):
        client.generate_structured(system="", prompt="", schema=RootCause)


def test_anthropic_errors_are_wrapped():
    client, _ = _anthropic(error=RuntimeError("boom"))
    with pytest.raises(LLMError, match="Anthropic request failed: boom"):
        client.generate_structured(system="", prompt="", schema=RootCause)


def _openai(content, finish="stop"):
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        msg = SimpleNamespace(content=content)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish)])

    sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return OpenAIClient(model="gpt-test", client=sdk), calls


def test_openai_validates_locally():
    client, calls = _openai(ROOT_CAUSE.model_dump_json())
    assert client.generate_structured(system="s", prompt="p", schema=RootCause) == ROOT_CAUSE
    assert calls[0]["response_format"] == {"type": "json_object"}
    assert '"probable_cause"' in calls[0]["messages"][0]["content"]


def test_openai_schema_violation_and_truncation():
    client, _ = _openai(json.dumps({"title": "x"}))
    with pytest.raises(LLMError, match="did not match the schema"):
        client.generate_structured(system="", prompt="", schema=RootCause)
    client, _ = _openai("{", finish="length")
    with pytest.raises(LLMError, match="truncated"):
        client.generate_structured(system="", prompt="", schema=RootCause)
