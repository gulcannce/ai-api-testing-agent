"""Command-line interface.

apiagent demo                                   # zero setup: in-process demo API, mock LLM
apiagent plan --spec openapi.yaml --out plan.json
apiagent run  --spec openapi.yaml --base-url http://localhost:8000 --out reports/
apiagent run  --spec openapi.yaml --app demo_api.main:app --mock
"""

from __future__ import annotations

import importlib
import json
import os
import sys
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlparse

import httpx
import typer
from dotenv import find_dotenv, load_dotenv
from pydantic import ValidationError

from apiagent import __version__
from apiagent.agent import PlanningError, build_plan
from apiagent.llm import PROVIDERS, BaseLLMClient, LLMError, get_client
from apiagent.models import ApiSpec, Category, TestPlan
from apiagent.parser import SpecError, load_spec
from apiagent.reporter import analyze, to_markdown, write_report
from apiagent.runner import Credentials, RunConfig, run_plan

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Plan, run and explain API tests from an OpenAPI contract.",
)

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "testserver", "0.0.0.0"}
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
DEMO_SPEC = Path(__file__).resolve().parents[2] / "demo_api" / "openapi.yaml"


class CategoryOpt(StrEnum):
    positive = "positive"
    negative = "negative"
    auth = "auth"
    boundary = "boundary"
    fuzz = "fuzz"


def _version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def main_callback(
    version: bool = typer.Option(False, "--version", callback=_version, is_eager=True),
) -> None:
    load_dotenv(find_dotenv(usecwd=True))  # the user's working directory, not the package's


def _fail(message: str, code: int = 2) -> typer.Exit:
    typer.secho(message, fg=typer.colors.RED, err=True)
    return typer.Exit(code)


def _client(mock: bool, provider: str | None, model: str | None) -> BaseLLMClient:
    try:
        return get_client("mock" if mock else provider, model)
    except LLMError as exc:
        raise _fail(str(exc)) from exc


def _spec(path: Path) -> ApiSpec:
    try:
        return load_spec(path)
    except SpecError as exc:
        raise _fail(f"Invalid spec: {exc}") from exc


def _plan(
    spec: ApiSpec,
    client: BaseLLMClient,
    categories: list[CategoryOpt] | None,
    endpoints: list[str] | None,
) -> TestPlan:
    try:
        return build_plan(
            spec,
            client,
            categories={Category(c.value) for c in categories} if categories else None,
            endpoints=set(endpoints) if endpoints else None,
        )
    except PlanningError as exc:
        raise _fail(str(exc), 1) from exc


def _load_app(target: str):
    """Import `module:attr`; a trailing `()` calls a factory, so every run gets a fresh app."""
    module_name, _, attr = target.partition(":")
    factory = attr.endswith("()")
    attr = attr.removesuffix("()")
    if not attr:
        raise _fail("--app must look like 'package.module:app' or 'package.module:create_app()'")
    sys.path.insert(0, os.getcwd())
    try:
        obj = getattr(importlib.import_module(module_name), attr)
        return obj() if factory else obj
    except (ImportError, AttributeError, TypeError) as exc:
        raise _fail(f"Cannot load ASGI app {target!r}: {exc}") from exc


def _summary(report) -> None:
    run = report.run
    color = typer.colors.GREEN if not report.groups else typer.colors.RED
    typer.secho(
        f"{len(run.results)} cases · {run.count('passed')} passed · {run.count('failed')} failed · "
        f"{run.count('skipped')} skipped · {len(report.groups)} defect(s) · {run.duration_ms / 1000:.1f} s",
        fg=color,
        err=True,
    )
    for g in report.groups:
        typer.secho(f"  [{g.analysis.severity.value}] {g.analysis.title}", err=True)


SpecOpt = typer.Option(
    ..., "--spec", "-s", exists=True, dir_okay=False, help="OpenAPI/Swagger file (JSON or YAML)."
)
ProviderOpt = typer.Option(
    None, "--provider", "-p", help=f"One of {', '.join(PROVIDERS)}. Default: $LLM_PROVIDER or mock."
)
ModelOpt = typer.Option(None, "--model", "-m", help="Override the provider's model.")
MockOpt = typer.Option(False, "--mock", help="Use the deterministic offline provider.")
CategoryFilter = typer.Option(None, "--category", "-c", help="Only these categories (repeatable).")
EndpointFilter = typer.Option(
    None, "--endpoint", "-e", help='Only these endpoints, e.g. "POST /orders" (repeatable).'
)


@app.command()
def plan(
    spec: Path = SpecOpt,
    out: Path | None = typer.Option(
        None, "--out", "-o", help="Write the plan JSON here (default: stdout)."
    ),
    provider: str | None = ProviderOpt,
    model: str | None = ModelOpt,
    mock: bool = MockOpt,
    category: list[CategoryOpt] | None = CategoryFilter,
    endpoint: list[str] | None = EndpointFilter,
) -> None:
    """Design test cases from the contract without calling the API."""
    api = _spec(spec)
    test_plan = _plan(api, _client(mock, provider, model), category, endpoint)
    text = test_plan.model_dump_json(indent=2) + "\n"
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        typer.echo(f"wrote {out} ({len(test_plan.cases)} cases)", err=True)
    else:
        typer.echo(text, nl=False)


@app.command()
def run(
    spec: Path = SpecOpt,
    base_url: str | None = typer.Option(
        None, "--base-url", "-u", help="API root URL. Default: the spec's first server."
    ),
    asgi_app: str | None = typer.Option(
        None, "--app", help="Run in-process against an ASGI app, e.g. demo_api.main:app."
    ),
    plan_file: Path | None = typer.Option(
        None,
        "--plan",
        exists=True,
        dir_okay=False,
        help="Execute a saved plan instead of planning.",
    ),
    out: Path = typer.Option(
        Path("reports"), "--out", "-o", file_okay=False, help="Report directory."
    ),
    token: str | None = typer.Option(
        None, "--token", envvar="API_TOKEN", help="Bearer token (privileged). Env: API_TOKEN."
    ),
    limited_token: str | None = typer.Option(
        None,
        "--limited-token",
        envvar="API_TOKEN_LIMITED",
        help="Low-privilege token for 403 checks. Env: API_TOKEN_LIMITED.",
    ),
    sla_ms: int = typer.Option(
        1000, "--sla-ms", min=1, help="Latency budget when the spec sets no x-sla-ms."
    ),
    timeout: float = typer.Option(
        10.0, "--timeout", min=0.1, help="Per-request timeout in seconds."
    ),
    concurrency: int = typer.Option(5, "--concurrency", min=1, max=50),
    allow_writes: bool = typer.Option(
        False, "--allow-writes", help="Allow POST/PUT/PATCH/DELETE against a non-local host."
    ),
    provider: str | None = ProviderOpt,
    model: str | None = ModelOpt,
    mock: bool = MockOpt,
    category: list[CategoryOpt] | None = CategoryFilter,
    endpoint: list[str] | None = EndpointFilter,
) -> None:
    """Plan (or load a plan), execute it, analyse failures and write Markdown + JSON reports.

    Exit codes: 0 all passed, 1 failures found, 2 usage/spec/connection error.
    """
    api = _spec(spec)
    client = _client(mock, provider, model)
    if plan_file:
        try:
            test_plan = TestPlan.model_validate(json.loads(plan_file.read_text(encoding="utf-8")))
        except (ValueError, ValidationError) as exc:
            raise _fail(f"Invalid plan file: {exc}") from exc
    else:
        test_plan = _plan(api, client, category, endpoint)

    transport = None
    if asgi_app:
        transport = httpx.ASGITransport(app=_load_app(asgi_app))
        url = base_url or "http://testserver"
    else:
        url = base_url or api.base_url
        if not url:
            raise _fail("No --base-url given and the spec defines no servers.")
        host = urlparse(url).hostname or ""
        writes = {api.endpoint(c.endpoint).method for c in test_plan.cases} & WRITE_METHODS
        if host not in LOCAL_HOSTS and writes and not allow_writes:
            raise _fail(
                f"Refusing to send {', '.join(sorted(writes))} requests to {host}: the plan creates "
                "and deletes data. Use a test environment, or pass --allow-writes."
            )

    if not token and any(api.endpoint(c.endpoint).requires_auth for c in test_plan.cases):
        typer.secho(
            "Warning: the spec requires authentication but no token is set (--token / API_TOKEN); "
            "authenticated cases will fail with 401.",
            fg=typer.colors.YELLOW,
            err=True,
        )
    result = run_plan(
        api,
        test_plan,
        base_url=url,
        transport=transport,
        creds=Credentials(token=token, limited_token=limited_token),
        config=RunConfig(sla_ms=sla_ms, timeout_s=timeout, concurrency=concurrency),
    )
    if result.results and all(
        any(c.name.value == "transport" for c in r.failed_checks)
        for r in result.results
        if not r.skipped
    ):
        raise _fail(f"Could not reach {url}: every request failed at the transport level.")

    report = analyze(result, client)
    for path in write_report(report, out):
        typer.echo(f"wrote {path}", err=True)
    _summary(report)
    if report.groups:
        raise typer.Exit(1)


@app.command()
def demo(
    out: Path = typer.Option(Path("reports"), "--out", "-o", file_okay=False),
    provider: str | None = ProviderOpt,
    model: str | None = ModelOpt,
    show: bool = typer.Option(False, "--show", help="Print the Markdown report to stdout."),
) -> None:
    """Zero-setup demo: test the bundled buggy Bookstore API in-process."""
    from demo_api.main import ADMIN_TOKEN, USER_TOKEN, create_app

    api = _spec(DEMO_SPEC)
    client = _client(provider is None, provider, model)
    test_plan = _plan(api, client, None, None)
    result = run_plan(
        api,
        test_plan,
        base_url="http://testserver",
        transport=httpx.ASGITransport(app=create_app()),
        creds=Credentials(token=ADMIN_TOKEN, limited_token=USER_TOKEN),
    )
    report = analyze(result, client)
    for path in write_report(report, out, "demo-report"):
        typer.echo(f"wrote {path}", err=True)
    if show:
        typer.echo(to_markdown(report), nl=False)
    _summary(report)
    raise typer.Exit(1 if report.groups else 0)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
