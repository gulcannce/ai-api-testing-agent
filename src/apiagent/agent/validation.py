"""Checks a plan against the spec. Problems are returned as text and fed back to the LLM."""

from __future__ import annotations

import re

from apiagent.models import ApiSpec, AuthMode, TestCase

PLACEHOLDER = re.compile(r"{([^{}]+)}")


def check_cases(cases: list[TestCase], spec: ApiSpec) -> list[str]:
    problems: list[str] = []
    seen: set[str] = set()
    keys = {ep.key: ep for ep in spec.endpoints}
    for c in cases:
        if c.id in seen:
            problems.append(f"duplicate case id {c.id!r}")
        seen.add(c.id)
        ep = keys.get(c.endpoint)
        if ep is None:
            problems.append(f"{c.id}: unknown endpoint {c.endpoint!r}; valid: {sorted(keys)}")
            continue
        needed = set(PLACEHOLDER.findall(ep.path))
        if missing := needed - set(c.path_params):
            problems.append(f"{c.id}: missing path params {sorted(missing)}")
        if extra := set(c.path_params) - needed:
            problems.append(f"{c.id}: unknown path params {sorted(extra)}")
        if c.auth == AuthMode.LIMITED and 403 not in ep.documented_statuses():
            problems.append(f"{c.id}: 'limited' auth is only for endpoints that document 403")
    return problems
