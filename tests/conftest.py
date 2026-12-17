from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from apiagent.agent import build_plan
from apiagent.llm import MockLLMClient
from apiagent.models import ApiSpec, TestPlan
from apiagent.parser import load_spec
from apiagent.runner import Credentials, RunConfig, run_plan
from demo_api.main import ADMIN_TOKEN, USER_TOKEN, create_app

ROOT = Path(__file__).parents[1]
DEMO_SPEC = ROOT / "demo_api" / "openapi.yaml"
FAST_DELAY_S = 0.6  # still above the 500 ms SLA, but keeps the suite quick


@pytest.fixture(scope="session")
def spec() -> ApiSpec:
    return load_spec(DEMO_SPEC)


@pytest.fixture(scope="session")
def plan(spec) -> TestPlan:
    return build_plan(spec, MockLLMClient())


@pytest.fixture(scope="session")
def demo_run(spec, plan):
    """One full run against a fresh in-process demo API, shared by integration tests."""
    return run_plan(
        spec,
        plan,
        transport=httpx.ASGITransport(app=create_app(search_delay_s=FAST_DELAY_S)),
        creds=Credentials(token=ADMIN_TOKEN, limited_token=USER_TOKEN),
        config=RunConfig(),
    )
