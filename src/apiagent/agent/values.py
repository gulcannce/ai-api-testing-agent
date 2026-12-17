"""Deterministic value synthesis from JSON schemas (valid examples and boundary values)."""

from __future__ import annotations

from typing import Any

FORMAT_EXAMPLES = {
    "email": "qa.user@example.com",
    "uuid": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "date": "2026-01-15",
    "date-time": "2026-01-15T10:30:00Z",
    "uri": "https://example.com/resource",
}
TYPE_NAMES = {"integer", "number", "string", "boolean", "array", "object"}


def schema_type(schema: dict) -> str | None:
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), None)
    if t is None and "properties" in schema:
        return "object"
    return t if t in TYPE_NAMES else None


def string_of_length(n: int, seed: str = "sample") -> str:
    seed = seed or "x"
    return (seed * (n // len(seed) + 1))[:n]


def example_for(schema: dict, depth: int = 0) -> Any:
    """A value that satisfies `schema` (as far as min/max/length/enum/format go)."""
    for key in ("example", "default"):
        if key in schema:
            return schema[key]
    if schema.get("enum"):
        return schema["enum"][0]
    t = schema_type(schema)
    if t == "integer":
        low = schema.get("minimum", 1)
        high = schema.get("maximum")
        value = max(int(low), 1) if low <= 1 else int(low)
        return min(value, int(high)) if high is not None else value
    if t == "number":
        low = schema.get("minimum", 1.0)
        high = schema.get("maximum")
        value = max(float(low), 1.0)
        return min(value, float(high)) if high is not None else value
    if t == "string":
        if schema.get("format") in FORMAT_EXAMPLES:
            return FORMAT_EXAMPLES[schema["format"]]
        low, high = schema.get("minLength", 0), schema.get("maxLength")
        n = max(low, 6)
        return string_of_length(min(n, high) if high is not None else n)
    if t == "boolean":
        return True
    if t == "array":
        if depth > 4:
            return []
        return [example_for(schema.get("items") or {}, depth + 1)] * max(
            1, schema.get("minItems", 1)
        )
    if t == "object" or "properties" in schema:
        if depth > 4:
            return {}
        return {
            name: example_for(sub, depth + 1)
            for name, sub in (schema.get("properties") or {}).items()
        }
    return "sample"


def wrong_type_value(schema: dict) -> Any:
    """A value of a different JSON type than the schema expects."""
    return {
        "integer": "not-a-number",
        "number": "not-a-number",
        "string": 12345,
        "boolean": "not-a-boolean",
        "array": "not-an-array",
        "object": "not-an-object",
    }.get(schema_type(schema) or "")


def boundaries(schema: dict, seed: Any = None) -> list[tuple[str, Any, bool]]:
    """(label, value, is_valid) for each documented limit: just outside and exactly at it."""
    out: list[tuple[str, Any, bool]] = []
    t = schema_type(schema)
    if t in ("integer", "number"):
        step = 1 if t == "integer" else 0.01
        if "minimum" in schema:
            m = schema["minimum"]
            out += [("min-minus-1", round(m - step, 2), False), ("min", m, True)]
        if "maximum" in schema:
            m = schema["maximum"]
            out += [("max", m, True), ("max-plus-1", round(m + step, 2), False)]
    elif t == "string":
        base = seed if isinstance(seed, str) and seed else "sample"
        if schema.get("minLength", 0) > 0:
            m = schema["minLength"]
            out += [
                ("min-length-minus-1", string_of_length(m - 1, base), False),
                ("min-length", string_of_length(m, base), True),
            ]
        if "maxLength" in schema:
            m = schema["maxLength"]
            out += [
                ("max-length", string_of_length(m, base), True),
                ("max-length-plus-1", string_of_length(m + 1, base), False),
            ]
    return out
