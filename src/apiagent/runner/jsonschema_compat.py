"""Convert OpenAPI 3.0 schema dialect to JSON Schema 2020-12 for response validation."""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator


def to_json_schema(schema: Any) -> Any:
    if isinstance(schema, list):
        return [to_json_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: to_json_schema(v) for k, v in schema.items() if k not in ("nullable", "example")}
    if schema.get("nullable") is True:
        if "type" in out:
            types = out["type"] if isinstance(out["type"], list) else [out["type"]]
            out["type"] = [*types, "null"]
        elif "enum" in out:
            out["enum"] = [*out["enum"], None]
    for bound in ("Minimum", "Maximum"):
        key, plain = f"exclusive{bound}", bound.lower()
        if out.get(key) is True and plain in out:
            out[key] = out.pop(plain)
        elif out.get(key) is False:
            out.pop(key)
    return out


def schema_errors(instance: Any, schema: dict, limit: int = 5) -> list[str]:
    validator = Draft202012Validator(to_json_schema(schema))
    errors = sorted(validator.iter_errors(instance), key=lambda e: list(e.absolute_path))
    out = []
    for err in errors[:limit]:
        where = "/".join(str(p) for p in err.absolute_path) or "(root)"
        out.append(f"{where}: {err.message[:200]}")
    if len(errors) > limit:
        out.append(f"... and {len(errors) - limit} more")
    return out
