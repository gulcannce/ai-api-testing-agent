"""Read an OpenAPI 3.x or Swagger 2.0 document (JSON or YAML) into an `ApiSpec`.

Local `$ref`s are resolved inline (with a cycle guard), so downstream code only ever
sees plain JSON schemas. Remote refs are rejected rather than fetched: loading a spec must
never make network calls.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import yaml

from apiagent.models import ApiSpec, Endpoint, Parameter

METHODS = ("get", "post", "put", "patch", "delete")
MAX_REF_DEPTH = 32


class SpecError(ValueError):
    pass


def load_spec(path: Path) -> ApiSpec:
    text = path.read_text(encoding="utf-8")
    try:
        doc = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise SpecError(f"{path} is not valid JSON/YAML: {exc}") from exc
    return parse_spec(doc)


def parse_spec(doc: Any) -> ApiSpec:
    if not isinstance(doc, dict):
        raise SpecError("specification must be a JSON/YAML object")
    if str(doc.get("openapi", "")).startswith("3."):
        return _parse(doc, swagger2=False)
    if str(doc.get("swagger", "")) == "2.0":
        return _parse(doc, swagger2=True)
    raise SpecError("unsupported document: expected 'openapi: 3.x' or 'swagger: \"2.0\"'")


def _resolve(node: Any, root: dict, depth: int = 0) -> Any:
    if depth > MAX_REF_DEPTH:
        raise SpecError("$ref nesting too deep (cyclic schema?)")
    if isinstance(node, dict):
        if "$ref" in node:
            ref = node["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#/"):
                raise SpecError(f"only local $refs are supported, got {ref!r}")
            target: Any = root
            for part in ref[2:].split("/"):
                part = part.replace("~1", "/").replace("~0", "~")
                if not isinstance(target, dict) or part not in target:
                    raise SpecError(f"unresolvable $ref {ref!r}")
                target = target[part]
            merged = {**copy.deepcopy(target), **{k: v for k, v in node.items() if k != "$ref"}}
            return _resolve(merged, root, depth + 1)
        return {k: _resolve(v, root, depth + 1) for k, v in node.items()}
    if isinstance(node, list):
        return [_resolve(v, root, depth + 1) for v in node]
    return node


def _json_body_schema(content: dict | None) -> dict | None:
    if not content:
        return None
    for media, entry in content.items():
        if "json" in media:
            return (entry or {}).get("schema") or {}
    return None


def _parse(doc: dict, swagger2: bool) -> ApiSpec:
    root = doc
    info = doc.get("info") or {}
    base_url = None
    if swagger2:
        if doc.get("host"):
            scheme = (doc.get("schemes") or ["https"])[0]
            base_url = f"{scheme}://{doc['host']}{doc.get('basePath', '')}"
    elif doc.get("servers"):
        base_url = doc["servers"][0].get("url")

    global_security = doc.get("security") or []
    endpoints: list[Endpoint] = []
    for path, item in (doc.get("paths") or {}).items():
        item = _resolve(item or {}, root)
        shared = item.get("parameters") or []
        for method in METHODS:
            op = item.get(method)
            if not isinstance(op, dict):
                continue
            params_by_key = {(p["name"], p["in"]): p for p in shared}
            params_by_key.update({(p["name"], p["in"]): p for p in op.get("parameters") or []})

            parameters: list[Parameter] = []
            body_schema, body_required = None, False
            for p in params_by_key.values():
                if p["in"] == "body":  # Swagger 2.0
                    body_schema, body_required = p.get("schema") or {}, bool(p.get("required"))
                    continue
                if p["in"] not in ("path", "query", "header"):
                    continue
                schema = p.get("schema") or {
                    k: v
                    for k, v in p.items()
                    if k
                    in (
                        "type",
                        "format",
                        "enum",
                        "minimum",
                        "maximum",
                        "minLength",
                        "maxLength",
                        "default",
                    )
                }
                parameters.append(
                    Parameter(
                        name=p["name"],
                        location=p["in"],
                        required=bool(p.get("required")) or p["in"] == "path",
                        schema=schema,
                    )
                )

            if not swagger2 and op.get("requestBody"):
                rb = op["requestBody"]
                body_schema = _json_body_schema(rb.get("content"))
                body_required = bool(rb.get("required"))

            responses: dict[str, dict | None] = {}
            for code, resp in (op.get("responses") or {}).items():
                resp = resp or {}
                schema = resp.get("schema") if swagger2 else _json_body_schema(resp.get("content"))
                responses[str(code)] = schema

            security = op.get("security", global_security)
            endpoints.append(
                Endpoint(
                    method=method.upper(),
                    path=path,
                    operation_id=op.get("operationId") or f"{method}_{path}".replace("/", "_"),
                    summary=op.get("summary", ""),
                    parameters=sorted(parameters, key=lambda p: (p.location, p.name)),
                    request_body=body_schema,
                    request_body_required=body_required,
                    responses=responses,
                    # An empty requirement object ({}) means anonymous access is allowed.
                    requires_auth=bool(security) and all(bool(s) for s in security),
                    sla_ms=op.get("x-sla-ms"),
                )
            )
    if not endpoints:
        raise SpecError("specification defines no operations under 'paths'")
    return ApiSpec(
        title=info.get("title", "Untitled API"),
        version=str(info.get("version", "")),
        base_url=base_url,
        endpoints=endpoints,
    )
