# AI API Testing Agent

[![CI](https://github.com/gulcannce/ai-api-testing-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/gulcannce/ai-api-testing-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)
![License](https://img.shields.io/badge/license-MIT-green)

Point it at an **OpenAPI/Swagger contract** and it will design a test plan (positive,
negative, auth, boundary and fuzz cases), execute it against a live or in-process API
with `httpx`, check **status codes, latency budgets and response schemas**, then group
the failures into defects with a **root-cause analysis** in Markdown and JSON.

```console
$ apiagent demo
wrote reports/demo-report.md
wrote reports/demo-report.json
61 cases · 52 passed · 9 failed · 0 skipped · 3 defect(s) · 1.3 s
  [high] GET /books/{book_id} returns [500] instead of a client error
  [high] POST /orders accepts input the contract forbids on quantity
  [medium] GET /books/search exceeds its 500 ms latency budget
```

That run needs no API key and no server: it tests the bundled
[Bookstore demo API](demo_api/main.py), which has **three deliberately planted bugs**, and
finds exactly those three. The full output is in
[`docs/sample-report.md`](docs/sample-report.md).

## Why it is built this way

- **The contract is the oracle.** Every expected status, limit and response shape comes
  from the OpenAPI document, so a failure means "the implementation disagrees with the
  contract", not "the model guessed differently".
- **LLMs design and explain; code decides.** The model proposes test cases and root
  causes as Pydantic-validated structures. Pass/fail is decided by deterministic checks,
  and a plan that references unknown endpoints, misses path parameters or uses invalid
  JSON is sent back to the model with the exact errors.
- **Failures become defects, not noise.** Nine failing requests in the demo collapse into
  three defects, grouped by endpoint and symptom (`accepted-invalid-input`,
  `server-error-5xx`, `slow-response`, `auth-bypass`, `contract-violation`, …).
- **Safe by default.** Tokens are injected at send time and redacted from every report
  and LLM prompt. Write requests (POST/PUT/PATCH/DELETE) to a non-local host are refused
  unless you pass `--allow-writes`. Specs are parsed without network access (remote
  `$ref`s are rejected).
- **Runs offline.** `--mock` swaps the LLM for a deterministic rule engine behind the same
  interface, so the demo, the tests and CI need no secrets.

## Architecture

```mermaid
flowchart LR
    S[OpenAPI 3.x / Swagger 2.0<br/>JSON or YAML] --> P[parser<br/>resolve $refs, endpoints,<br/>params, schemas, x-sla-ms]
    P -->|ApiSpec| A[agent / planner<br/>one call per endpoint]
    A <-->|prompt + PlannedCases schema| L{{BaseLLMClient<br/>Anthropic · OpenAI · Mock}}
    A -->|validate vs spec,<br/>retry with feedback| A
    A -->|TestPlan| R[runner<br/>httpx, phased + concurrent]
    R <-->|HTTP or ASGI| API[(API under test)]
    R -->|status · latency ·<br/>JSON-schema checks| RR[RunResult]
    RR --> G[reporter<br/>group failures by symptom]
    G <-->|evidence, redacted| L
    G --> O1[report.md]
    G --> O2[report.json]
```

| Package | Responsibility |
|---|---|
| `apiagent.parser` | Loads OpenAPI 3.x and Swagger 2.0, resolves local `$ref`s with a cycle guard, extracts endpoints, parameters, request/response schemas, security and `x-sla-ms` |
| `apiagent.agent` | Plans test cases per endpoint through the LLM layer, decodes and validates them against the spec, retries with feedback; `rules.py` is the contract-driven rule engine behind `--mock` |
| `apiagent.runner` | Executes the plan with `httpx` (real HTTP or in-process ASGI), injects credentials, runs reads → writes → deletes in phases, checks status, latency and response schema |
| `apiagent.reporter` | Groups failures into defects, explains each with the LLM (rules as fallback), renders Markdown and JSON |
| `apiagent.llm` | `BaseLLMClient` with Anthropic, OpenAI and mock implementations, selected by `LLM_PROVIDER` |
| `demo_api/` | FastAPI Bookstore API, its contract (`openapi.yaml`) and three planted bugs |

### What gets tested

For every endpoint the planner derives, from the contract:

| Category | Cases |
|---|---|
| positive | The documented happy path with schema-valid example data |
| auth | No token and an invalid token (401); a low-privilege token (403) where 403 is documented |
| negative | Unknown ids (404), wrong-typed path params, missing required query params, missing body, missing required fields, wrong field types, values outside an `enum`, unknown fields when `additionalProperties: false` |
| boundary | Exactly at and just outside every `minimum`, `maximum`, `minLength` and `maxLength` |
| fuzz | Array/string/empty bodies, 2^63 integer overflow, negative numbers, SQL-injection, script-tag and Unicode strings, 10,000-character strings: each must be rejected with a 4xx or accepted, never a 5xx |

And every response is checked for:

| Check | Pass condition |
|---|---|
| status | One of the case's expected status codes |
| latency | Within the endpoint's `x-sla-ms`, or `--sla-ms` (default 1000 ms) |
| schema | Body validates against the documented schema for the returned status (OpenAPI `nullable` and 3.0 `exclusiveMinimum` are translated to JSON Schema 2020-12) |

Destructive cases are handled with care: DELETE requests run last, and the planner never
deletes real data only to probe a valid boundary.

## The demo API and its bugs

[`demo_api/openapi.yaml`](demo_api/openapi.yaml) is the contract;
[`demo_api/main.py`](demo_api/main.py) breaks it in three realistic ways:

| # | Bug | Contract says | Implementation does | How the agent catches it |
|---|---|---|---|---|
| 1 | Missing input validation | `quantity`: 1 to 10 | accepts 0, 11, -1, 2^63 | boundary + fuzz cases get 201 instead of 422; the schema check also flags `quantity: 0` and `total: -32.5` in the response |
| 2 | Wrong status code | unknown book → 404 | unhandled `KeyError` → 500 | not-found and below-minimum id cases |
| 3 | Slow response | `x-sla-ms: 500` on search | ~1.2 s per request | latency check on every successful search |

Everything else (auth, roles, the other validation rules) is implemented correctly, and
the agent reports no false positives on it. `tests/test_e2e_demo.py` pins this: the run
must produce exactly these three defects, in-process and over real HTTP.

## Quick start

Requires Python 3.11+.

```bash
git clone https://github.com/gulcannce/ai-api-testing-agent.git
cd ai-api-testing-agent
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

apiagent demo --show        # plan, run, analyse; prints the Markdown report
```

### Against a running server

```bash
uvicorn demo_api.main:app --port 8000          # terminal 1

cp .env.example .env                           # terminal 2 (holds the demo tokens)
apiagent run --spec demo_api/openapi.yaml --base-url http://localhost:8000 --mock
```

The run changes server state (it places orders and deletes a book), so restart the demo
server between runs. In-process runs avoid this by building a fresh app each time:

```bash
apiagent run --spec demo_api/openapi.yaml --app 'demo_api.main:create_app()' --mock
```

### With Claude or OpenAI

```bash
pip install -e ".[anthropic]"                  # or ".[openai]", or ".[all]"
export LLM_PROVIDER=anthropic ANTHROPIC_API_KEY=...
apiagent run --spec path/to/openapi.yaml --base-url http://localhost:8080
```

The LLM then designs the test cases and writes the root-cause analyses. Evidence sent to
it is capped at four examples per defect, with tokens redacted. If a provider call fails
during analysis, that defect falls back to the rule-based explanation and the report says
so.

## CLI

```text
apiagent plan  --spec FILE [--out plan.json] [--category C]... [--endpoint "METHOD /path"]...
apiagent run   --spec FILE (--base-url URL | --app module:app | --app 'module:factory()')
               [--plan plan.json] [--out reports/] [--token T] [--limited-token T]
               [--sla-ms 1000] [--timeout 10] [--concurrency 5] [--allow-writes]
               [--category C]... [--endpoint "METHOD /path"]...
apiagent demo  [--out reports/] [--show] [--provider P]

common: --mock | --provider mock|anthropic|openai, --model NAME
```

| Exit code | Meaning |
|---|---|
| 0 | Every case passed |
| 1 | Defects found (report written) |
| 2 | Usage error: invalid spec or plan, unknown provider, unreachable target, writes refused |

`plan` and `run --plan` split design from execution: review or edit the plan (it is plain
JSON), commit it, and replay it in CI without calling an LLM.

## Configuration

| Variable | Purpose |
|---|---|
| `LLM_PROVIDER` | `mock` (default), `anthropic` or `openai` |
| `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` | Claude credentials and model (default `claude-opus-5-5`) |
| `OPENAI_API_KEY`, `OPENAI_MODEL` | OpenAI credentials and model (default `gpt-4.1`) |
| `API_TOKEN` | Bearer token for the API under test (privileged) |
| `API_TOKEN_LIMITED` | Low-privilege token for 403 checks; those cases are skipped without it |

A `.env` file in the working directory is loaded automatically. See
[`.env.example`](.env.example).

## Report

`report.md` contains a summary, one section per defect (severity, observed symptom,
probable cause, suggested fix, evidence), a coverage matrix of endpoints × categories,
the failing requests and responses, and a table of every case. `report.json` holds the
same data with the complete plan and results. Excerpt from
[`docs/sample-report.md`](docs/sample-report.md):

> ### 2. 🟧 POST /orders accepts input the contract forbids on quantity
>
> **Severity:** high · **Endpoint:** `POST /orders` · **Symptom:** `accepted-invalid-input` · **Confidence:** 85% · **Failing cases:** 4
>
> **Probable cause:** Request validation does not enforce the constraints declared in the OpenAPI contract on quantity (e.g. minimum/maximum or length limits missing from the request model), so out-of-range values reach business logic.
>
> - createOrder-boundary-quantity-min-minus-1: expected 422, got 201; quantity: 0 is less than the minimum of 1
> - createOrder-fuzz-quantity-negative: expected 404 or 422, got 201; quantity: -1 is less than the minimum of 1; total: -32.5 is less than the minimum of 0

| Endpoint | positive | negative | auth | boundary | fuzz |
|---|---|---|---|---|---|
| `GET /books/search` | ❌ 0/1 | ✅ 1/1 | ✅ 2/2 | ❌ 2/4 | — |
| `GET /books/{book_id}` | ✅ 1/1 | ❌ 1/2 | ✅ 2/2 | ❌ 1/2 | — |
| `DELETE /books/{book_id}` | ✅ 1/1 | ✅ 2/2 | ✅ 3/3 | ✅ 1/1 | — |
| `POST /orders` | ✅ 1/1 | ✅ 7/7 | ✅ 2/2 | ❌ 8/10 | ❌ 9/11 |

## Testing

```bash
pytest                                   # 126 tests, no API key needed
pytest --cov=apiagent --cov-report=term-missing
ruff check . && ruff format --check .
ANTHROPIC_API_KEY=... pytest -m live     # optional: real provider round trip
```

| Area | What is covered |
|---|---|
| Parser | OpenAPI 3 and Swagger 2.0, `$ref` resolution, path-level vs operation parameters, security inheritance, remote/cyclic/unresolvable refs, invalid documents |
| Planner | Rules per category, boundaries and expectations, destructive-case safety, the LLM schema round trip, decode errors, plan validation, retry with feedback, giving up |
| Runner | Token injection and redaction, every auth mode, skipped cases, status/latency/schema checks, truncated bodies, transport errors, URL encoding, phase ordering (against `httpx.MockTransport`) |
| Reporter | Symptom classification, grouping, every rule-based explanation, LLM analysis and fallback, severity ordering, Markdown/JSON output with no token leaks |
| CLI | Every command and exit code, env tokens, saved plans, write protection, unreachable targets, app factories |
| End to end | The demo run finds exactly the three planted bugs, in-process and over real HTTP via uvicorn |
| Providers | Anthropic and OpenAI clients against SDK fakes; the plan schema is accepted by the Anthropic SDK's strict-schema transform |

CI runs lint and the suite on Python 3.11 to 3.13, then runs `apiagent demo` and fails if
it does not report exactly three defects. The demo report is uploaded as a build artifact.

## Limitations and roadmap

- Auth support is bearer tokens; API keys in headers/query and OAuth flows are next.
- Only JSON request and response bodies are tested (no multipart or form data).
- Stateful flows (create, then read, then delete the same resource) are not chained yet;
  each case is independent.
- Latency is a single-request measurement, not a load test.
- Planned: chained scenarios, an HTML report, JUnit XML for CI dashboards, and
  regression detection by diffing two `report.json` files.

## License

[MIT](LICENSE)
