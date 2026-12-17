from __future__ import annotations

import json
import re

import pytest
from typer.testing import CliRunner

from apiagent.cli import app
from tests.conftest import DEMO_SPEC

runner = CliRunner()


def plain(text: str) -> str:
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    return " ".join(re.sub(r"[│╭╮╰╯─]", " ", text).split())


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for var in ("LLM_PROVIDER", "API_TOKEN", "API_TOKEN_LIMITED"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("DEMO_SEARCH_DELAY_S", "0.6")


def test_plan_to_stdout():
    res = runner.invoke(app, ["plan", "--spec", str(DEMO_SPEC), "--mock", "-c", "auth"])
    assert res.exit_code == 0, res.output
    cases = json.loads(res.stdout)["cases"]
    assert cases and {c["category"] for c in cases} == {"auth"}


def test_plan_to_file(tmp_path):
    out = tmp_path / "plan.json"
    res = runner.invoke(
        app, ["plan", "-s", str(DEMO_SPEC), "--mock", "-e", "GET /health", "-o", str(out)]
    )
    assert res.exit_code == 0
    assert len(json.loads(out.read_text())["cases"]) == 1


def test_run_in_process_finds_bugs(tmp_path):
    res = runner.invoke(
        app,
        [
            "run",
            "-s",
            str(DEMO_SPEC),
            "--app",
            "demo_api.main:create_app()",
            "--mock",
            "-o",
            str(tmp_path),
            "--token",
            "demo-admin-token",
            "--limited-token",
            "demo-user-token",
        ],
    )
    assert res.exit_code == 1, res.output  # failures found
    assert "3 defect(s)" in res.stderr
    assert (tmp_path / "report.md").exists() and (tmp_path / "report.json").exists()


def test_run_passes_when_filtered_to_healthy_endpoint(tmp_path):
    res = runner.invoke(
        app,
        [
            "run",
            "-s",
            str(DEMO_SPEC),
            "--app",
            "demo_api.main:create_app()",
            "--mock",
            "-e",
            "GET /health",
            "-o",
            str(tmp_path),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "0 defect(s)" in res.stderr


def test_tokens_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("API_TOKEN", "demo-admin-token")
    res = runner.invoke(
        app,
        [
            "run",
            "-s",
            str(DEMO_SPEC),
            "--app",
            "demo_api.main:create_app()",
            "--mock",
            "-e",
            "GET /books",
            "-c",
            "positive",
            "-o",
            str(tmp_path),
        ],
    )
    assert res.exit_code == 0, res.output


def test_run_saved_plan(tmp_path):
    plan = tmp_path / "plan.json"
    runner.invoke(
        app, ["plan", "-s", str(DEMO_SPEC), "--mock", "-e", "GET /health", "-o", str(plan)]
    )
    res = runner.invoke(
        app,
        [
            "run",
            "-s",
            str(DEMO_SPEC),
            "--app",
            "demo_api.main:create_app()",
            "--plan",
            str(plan),
            "-o",
            str(tmp_path),
        ],
    )
    assert res.exit_code == 0, res.output


def test_invalid_plan_file(tmp_path):
    plan = tmp_path / "plan.json"
    plan.write_text('{"cases": [{"id": 1}]}')
    res = runner.invoke(
        app,
        ["run", "-s", str(DEMO_SPEC), "--app", "demo_api.main:create_app()", "--plan", str(plan)],
    )
    assert res.exit_code == 2 and "Invalid plan file" in res.stderr


def test_refuses_writes_against_remote_host(tmp_path):
    res = runner.invoke(
        app,
        [
            "run",
            "-s",
            str(DEMO_SPEC),
            "--mock",
            "-u",
            "https://api.example.com",
            "-o",
            str(tmp_path),
        ],
    )
    assert res.exit_code == 2
    assert "Refusing to send DELETE, POST requests to api.example.com" in plain(res.stderr)


def test_unreachable_server_is_a_usage_error(tmp_path):
    res = runner.invoke(
        app,
        [
            "run",
            "-s",
            str(DEMO_SPEC),
            "--mock",
            "-u",
            "http://127.0.0.1:9",
            "-e",
            "GET /health",
            "--timeout",
            "1",
            "-o",
            str(tmp_path),
        ],
    )
    assert res.exit_code == 2
    assert "Could not reach" in res.stderr


def test_invalid_spec(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("swagger: '1.0'")
    res = runner.invoke(app, ["plan", "-s", str(bad), "--mock"])
    assert res.exit_code == 2 and "Invalid spec" in res.stderr


def test_unknown_provider(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    res = runner.invoke(app, ["plan", "-s", str(DEMO_SPEC)])
    assert res.exit_code == 2 and "Unknown LLM_PROVIDER" in res.stderr


def test_module_level_app_also_works(tmp_path):
    res = runner.invoke(
        app,
        [
            "run",
            "-s",
            str(DEMO_SPEC),
            "--app",
            "demo_api.main:app",
            "--mock",
            "-e",
            "GET /health",
            "-o",
            str(tmp_path),
        ],
    )
    assert res.exit_code == 0, res.output


def test_bad_app_reference():
    res = runner.invoke(app, ["run", "-s", str(DEMO_SPEC), "--mock", "--app", "no_such_module:app"])
    assert res.exit_code == 2 and "Cannot load ASGI app" in res.stderr


def test_demo_command(tmp_path):
    res = runner.invoke(app, ["demo", "-o", str(tmp_path), "--show"])
    assert res.exit_code == 1
    assert "# API test report: Bookstore Demo API" in res.stdout
    assert "3 defect(s)" in res.stderr
    assert (tmp_path / "demo-report.md").exists()


def test_version():
    from apiagent import __version__

    assert runner.invoke(app, ["--version"]).stdout.strip() == __version__


def test_dotenv_is_loaded_from_working_directory(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("API_TOKEN=demo-admin-token\n")
    monkeypatch.chdir(tmp_path)
    res = runner.invoke(
        app,
        [
            "run",
            "-s",
            str(DEMO_SPEC),
            "--app",
            "demo_api.main:create_app()",
            "--mock",
            "-e",
            "GET /books",
            "-c",
            "positive",
            "-o",
            str(tmp_path / "r"),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "Warning" not in res.stderr


def test_missing_token_warns_and_explains(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    res = runner.invoke(
        app,
        [
            "run",
            "-s",
            str(DEMO_SPEC),
            "--app",
            "demo_api.main:create_app()",
            "--mock",
            "-e",
            "GET /books",
            "-c",
            "positive",
            "-o",
            str(tmp_path / "r"),
        ],
    )
    assert res.exit_code == 1
    assert "no token is set" in plain(res.stderr)
    assert "rejected the configured credentials" in res.stderr
