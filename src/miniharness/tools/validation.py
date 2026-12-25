"""Check a tool call's arguments against the tool's parameter schema.

The schema sent to the model is only a hint; this is the enforcement (DECISIONS.md
D241). It covers the JSON Schema keywords the tools here use: `type`, `required`,
`properties`, `additionalProperties: false`, `items` and `enum`. Other keywords
are not checked, so a tool that relies on one must check it itself.
"""

import math
from typing import Any

_TYPES: dict[str, type | tuple[type, ...]] = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "integer": int,
    "number": (int, float),
    "null": type(None),
}


def check_arguments(schema: dict[str, Any], value: Any, where: str = "") -> None:
    """Raise TypeError or ValueError, naming the argument, if `value` breaks `schema`."""
    label = where or "arguments"
    if (expected := schema.get("type")) is not None:
        names = [expected] if isinstance(expected, str) else expected
        if not any(_is_a(value, name) for name in names):
            raise TypeError(
                f"{label} must be {' or '.join(names)}, not {type(value).__name__}"
            )
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{label} must be one of {schema['enum']}")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        if missing := [n for n in schema.get("required", ()) if n not in value]:
            raise TypeError(f"{label} is missing {', '.join(missing)}")
        for name, item in value.items():
            if name in properties:
                check_arguments(properties[name], item, f"{where}.{name}".lstrip("."))
            elif schema.get("additionalProperties") is False:
                raise TypeError(f"{label} has an unexpected {name!r}")
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            check_arguments(schema["items"], item, f"{label}[{i}]")


def _is_a(value: Any, name: str) -> bool:
    if isinstance(value, bool) and name != "boolean":
        return False  # in Python a bool is an int; in JSON it isn't
    if isinstance(value, float) and not math.isfinite(value):
        return False  # NaN and Infinity aren't JSON, so they can't be replayed
    if name not in _TYPES:
        raise ValueError(f"the schema has an unknown type {name!r}")  # fail closed
    return isinstance(value, _TYPES[name])
