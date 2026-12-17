"""Markdown and JSON renderings of a `Report`."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from apiagent.models import Category, Report

ICON = {"passed": "✅", "failed": "❌", "skipped": "⏭️"}
SEVERITY_ICON = {"critical": "🟥", "high": "🟧", "medium": "🟨", "low": "⬜"}


def _md(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _snippet(value: object, limit: int = 300) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def to_json(report: Report) -> str:
    return json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"


def to_markdown(report: Report) -> str:
    run = report.run
    total = len(run.results)
    passed, failed, skipped = run.count("passed"), run.count("failed"), run.count("skipped")
    out = [
        f"# API test report: {run.spec_title}",
        "",
        f"Target: `{run.target}` · {total} cases in {run.duration_ms / 1000:.1f} s · "
        f"analysis: {report.analyzer}",
        "",
        "| Result | Cases |",
        "|---|---:|",
        f"| ✅ Passed | {passed} |",
        f"| ❌ Failed | {failed} |",
        f"| ⏭️ Skipped | {skipped} |",
        f"| **Defects found** | **{len(report.groups)}** |",
    ]

    if report.groups:
        out += ["", "## Defects", ""]
        for i, g in enumerate(report.groups, 1):
            a = g.analysis
            out += [
                f"### {i}. {SEVERITY_ICON[a.severity.value]} {a.title}",
                "",
                f"**Severity:** {a.severity.value} · **Endpoint:** `{g.endpoint}` · "
                f"**Symptom:** `{g.symptom_key}` · **Confidence:** {a.confidence:.0%} · "
                f"**Failing cases:** {len(g.case_ids)}",
                "",
                f"**Observed:** {a.symptom}",
                "",
                f"**Probable cause:** {a.probable_cause}",
                "",
                f"**Suggested fix:** {a.suggested_fix}",
                "",
                "<details><summary>Evidence</summary>",
                "",
                *[f"- {_md(e)}" for e in a.evidence],
                "",
                "</details>",
                "",
            ]

    # Endpoint x category matrix
    matrix: dict[str, Counter] = defaultdict(Counter)
    for r in run.results:
        matrix[r.case.endpoint][(r.case.category.value, r.outcome)] += 1
    cats = [c.value for c in Category]
    out += ["## Coverage by endpoint", "", "| Endpoint | " + " | ".join(cats) + " |"]
    out.append("|---|" + "---|" * len(cats))
    for endpoint, counts in matrix.items():
        cells = []
        for cat in cats:
            ok, bad = counts[(cat, "passed")], counts[(cat, "failed")]
            skip = counts[(cat, "skipped")]
            if not ok + bad + skip:
                cells.append("—")
                continue
            cell = f"{ok}/{ok + bad}"
            cells.append(("❌ " if bad else "✅ ") + cell + (f" (+{skip} skipped)" if skip else ""))
        out.append(f"| `{endpoint}` | " + " | ".join(cells) + " |")

    failures = [r for r in run.results if r.outcome == "failed"]
    if failures:
        out += ["", "## Failed cases", ""]
        for r in failures:
            req, resp = r.request, r.response
            out += [
                f"#### `{r.case.id}`",
                "",
                f"{r.case.title} — {r.case.rationale}",
                "",
                *[f"- **{c.name.value}:** {_md(c.message)}" for c in r.failed_checks],
                "",
                "```http",
                f"{req.method} {req.url}" if req else "(no request)",
            ]
            if req and req.body is not None:
                out.append(_snippet(req.body))
            out += [
                "",
                f"HTTP {resp.status} ({resp.elapsed_ms:.0f} ms)"
                if resp and resp.status
                else "(no response)",
            ]
            if resp and resp.body is not None:
                out.append(_snippet(resp.body))
            out += ["```", ""]

    out += [
        "## All cases",
        "",
        "| | Case | Category | Expected | Got | Time |",
        "|---|---|---|---|---|---:|",
    ]
    for r in run.results:
        got = r.response.status if r.response and r.response.status else "—"
        ms = f"{r.response.elapsed_ms:.0f} ms" if r.response else "—"
        out.append(
            f"| {ICON[r.outcome]} | `{r.case.id}` | {r.case.category.value} | "
            f"{', '.join(map(str, r.case.expected_status))} | {got} | {ms} |"
        )
    return "\n".join(out) + "\n"


def write_report(report: Report, out_dir: Path, stem: str = "report") -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md, js = out_dir / f"{stem}.md", out_dir / f"{stem}.json"
    md.write_text(to_markdown(report), encoding="utf-8")
    js.write_text(to_json(report), encoding="utf-8")
    return [md, js]
