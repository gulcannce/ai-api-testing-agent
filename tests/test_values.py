from __future__ import annotations

import pytest

from apiagent.agent.values import boundaries, example_for, string_of_length, wrong_type_value


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ({"type": "integer", "example": 7}, 7),
        ({"type": "integer", "default": 3}, 3),
        ({"type": "string", "enum": ["a", "b"]}, "a"),
        ({"type": "integer", "minimum": 5, "maximum": 9}, 5),
        ({"type": "integer", "maximum": 0, "minimum": -3}, 0),
        ({"type": "number"}, 1.0),
        ({"type": "string", "format": "email"}, "qa.user@example.com"),
        ({"type": "boolean"}, True),
        ({"type": ["string", "null"], "minLength": 8}, "samplesa"),
    ],
)
def test_example_for(schema, expected):
    assert example_for(schema) == expected


def test_example_respects_string_limits():
    assert len(example_for({"type": "string", "maxLength": 3})) == 3
    assert len(example_for({"type": "string", "minLength": 10})) == 10


def test_example_for_nested_object():
    schema = {
        "type": "object",
        "properties": {"tags": {"type": "array", "items": {"type": "string"}, "minItems": 2}},
    }
    assert example_for(schema) == {"tags": ["sample", "sample"]}


def test_integer_boundaries():
    assert boundaries({"type": "integer", "minimum": 1, "maximum": 10}) == [
        ("min-minus-1", 0, False),
        ("min", 1, True),
        ("max", 10, True),
        ("max-plus-1", 11, False),
    ]


def test_number_boundaries_use_cent_steps():
    assert boundaries({"type": "number", "minimum": 0})[0] == ("min-minus-1", -0.01, False)


def test_string_boundaries_use_seed():
    out = boundaries({"type": "string", "minLength": 3, "maxLength": 5}, "WELCOME")
    assert out == [
        ("min-length-minus-1", "WE", False),
        ("min-length", "WEL", True),
        ("max-length", "WELCO", True),
        ("max-length-plus-1", "WELCOM", False),
    ]


def test_no_boundaries_without_limits():
    assert boundaries({"type": "string"}) == []
    assert boundaries({"type": "boolean"}) == []


def test_wrong_type_value_differs_in_json_type():
    assert isinstance(wrong_type_value({"type": "integer"}), str)
    assert isinstance(wrong_type_value({"type": "string"}), int)
    assert wrong_type_value({}) is None


def test_string_of_length():
    assert string_of_length(0) == ""
    assert string_of_length(7, "ab") == "abababa"
