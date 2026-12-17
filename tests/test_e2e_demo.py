"""End-to-end: the agent must find exactly the three bugs planted in demo_api, nothing else."""

from __future__ import annotations

import socket
import threading
import time

import pytest

from apiagent.reporter import analyze
from apiagent.runner import Credentials, run_plan
from demo_api.main import ADMIN_TOKEN, USER_TOKEN, create_app
from tests.conftest import FAST_DELAY_S

PLANTED = {
    ("POST /orders", "accepted-invalid-input"),  # BUG 1: quantity bounds not enforced
    ("GET /books/{book_id}", "server-error-5xx"),  # BUG 2: KeyError -> 500 instead of 404
    ("GET /books/search", "slow-response"),  # BUG 3: ~1.2 s vs 500 ms SLA
}


def test_finds_exactly_the_planted_bugs(demo_run):
    report = analyze(demo_run)
    assert {(g.endpoint, g.symptom_key) for g in report.groups} == PLANTED


def test_nothing_is_skipped_and_most_cases_pass(demo_run):
    assert demo_run.count("skipped") == 0
    assert demo_run.count("passed") > 0.8 * len(demo_run.results)


def test_bug1_evidence(demo_run):
    report = analyze(demo_run)
    group = next(g for g in report.groups if g.symptom_key == "accepted-invalid-input")
    assert {
        "createOrder-boundary-quantity-min-minus-1",
        "createOrder-boundary-quantity-max-plus-1",
        "createOrder-fuzz-quantity-int-overflow",
        "createOrder-fuzz-quantity-negative",
    } <= set(group.case_ids)
    assert "quantity" in group.analysis.title
    # the schema check independently confirms the bad data reached the response
    r = next(
        r for r in demo_run.results if r.case.id == "createOrder-boundary-quantity-min-minus-1"
    )
    assert any("less than the minimum of 1" in c.message for c in r.failed_checks)


def test_bug2_evidence(demo_run):
    r = next(r for r in demo_run.results if r.case.id == "getBook-negative-book-id-not-found")
    assert r.response.status == 500


def test_bug3_evidence(demo_run):
    slow = [
        r
        for r in demo_run.results
        if r.case.endpoint == "GET /books/search" and r.outcome == "failed"
    ]
    assert slow and all(r.response.elapsed_ms >= FAST_DELAY_S * 1000 for r in slow)
    assert all(r.response.status == 200 for r in slow)  # functionally correct, just slow


def test_authorisation_is_enforced(demo_run):
    auth = [r for r in demo_run.results if r.case.category.value == "auth"]
    assert auth and all(r.passed for r in auth)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_server():
    uvicorn = pytest.importorskip("uvicorn")
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(search_delay_s=FAST_DELAY_S), host="127.0.0.1", port=port, log_level="error"
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started:
        if time.time() > deadline:
            pytest.fail("uvicorn did not start")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


def test_same_result_over_real_http(spec, plan, live_server):
    result = run_plan(
        spec,
        plan,
        base_url=live_server,
        creds=Credentials(token=ADMIN_TOKEN, limited_token=USER_TOKEN),
    )
    assert {(g.endpoint, g.symptom_key) for g in analyze(result).groups} == PLANTED
