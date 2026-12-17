from __future__ import annotations

import json

import pytest

from apiagent.parser import SpecError, load_spec, parse_spec


def test_demo_spec_endpoints(spec):
    assert spec.title == "Bookstore Demo API"
    assert spec.base_url == "http://localhost:8000"
    assert [e.key for e in spec.endpoints] == [
        "GET /health",
        "GET /books",
        "GET /books/search",
        "GET /books/{book_id}",
        "DELETE /books/{book_id}",
        "POST /orders",
    ]


def test_security_inheritance_and_override(spec):
    assert spec.endpoint("GET /health").requires_auth is False  # security: []
    assert spec.endpoint("GET /books").requires_auth is True  # global bearerAuth


def test_refs_are_resolved_inline(spec):
    order = spec.endpoint("POST /orders")
    assert order.request_body["properties"]["quantity"] == {
        "type": "integer",
        "minimum": 1,
        "maximum": 10,
        "example": 2,
    }
    assert "$ref" not in json.dumps(order.model_dump(by_alias=True))
    assert order.responses["401"]["required"] == ["detail"]  # via components/responses


def test_path_level_parameters_and_extensions(spec):
    ep = spec.endpoint("DELETE /books/{book_id}")
    assert [(p.name, p.location, p.required) for p in ep.parameters] == [("book_id", "path", True)]
    assert spec.endpoint("GET /books/search").sla_ms == 500
    assert ep.documented_statuses() == [204, 401, 403, 404]
    assert ep.responses["204"] is None  # no body
    assert ep.success_statuses() == [204]


def test_operation_parameter_overrides_path_level():
    doc = {
        "openapi": "3.0.0",
        "info": {"title": "t", "version": "1"},
        "paths": {
            "/x/{id}": {
                "parameters": [{"name": "id", "in": "path", "schema": {"type": "string"}}],
                "get": {
                    "parameters": [{"name": "id", "in": "path", "schema": {"type": "integer"}}],
                    "responses": {"200": {"description": "ok"}},
                },
            }
        },
    }
    ep = parse_spec(doc).endpoints[0]
    assert ep.parameters[0].schema_ == {"type": "integer"}
    assert ep.operation_id == "get__x_{id}"


def test_swagger_2(tmp_path):
    doc = {
        "swagger": "2.0",
        "info": {"title": "Pets", "version": "2"},
        "host": "api.example.com",
        "basePath": "/v1",
        "schemes": ["https"],
        "definitions": {
            "Pet": {
                "type": "object",
                "required": ["name"],
                "properties": {"name": {"type": "string"}},
            }
        },
        "paths": {
            "/pets": {
                "post": {
                    "operationId": "addPet",
                    "parameters": [
                        {
                            "name": "body",
                            "in": "body",
                            "required": True,
                            "schema": {"$ref": "#/definitions/Pet"},
                        },
                        {"name": "dry_run", "in": "query", "type": "boolean"},
                    ],
                    "responses": {
                        "201": {"description": "ok", "schema": {"$ref": "#/definitions/Pet"}}
                    },
                }
            }
        },
    }
    path = tmp_path / "swagger.json"
    path.write_text(json.dumps(doc))
    spec = load_spec(path)
    ep = spec.endpoints[0]
    assert spec.base_url == "https://api.example.com/v1"
    assert ep.request_body["required"] == ["name"] and ep.request_body_required
    assert ep.parameters[0].schema_ == {"type": "boolean"}
    assert ep.responses["201"]["properties"]["name"] == {"type": "string"}


@pytest.mark.parametrize(
    ("doc", "message"),
    [
        ([], "must be a JSON/YAML object"),
        ({"openapi": "2.5"}, "unsupported document"),
        ({"openapi": "3.0.0", "info": {}, "paths": {}}, "no operations"),
        (
            {
                "openapi": "3.0.0",
                "paths": {"/a": {"get": {"responses": {"200": {"$ref": "http://evil/x.yaml"}}}}},
            },
            "only local \\$refs",
        ),
        (
            {
                "openapi": "3.0.0",
                "paths": {"/a": {"get": {"responses": {"200": {"$ref": "#/nope"}}}}},
            },
            "unresolvable",
        ),
        (
            {
                "openapi": "3.0.0",
                "components": {"schemas": {"A": {"$ref": "#/components/schemas/A"}}},
                "paths": {
                    "/a": {"get": {"responses": {"200": {"$ref": "#/components/schemas/A"}}}}
                },
            },
            "too deep",
        ),
    ],
)
def test_invalid_documents(doc, message):
    with pytest.raises(SpecError, match=message):
        parse_spec(doc)


def test_invalid_yaml(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("openapi: [unclosed")
    with pytest.raises(SpecError, match="not valid JSON/YAML"):
        load_spec(path)
