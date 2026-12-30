"""Deterministic structured answers for tests: a minimal valid instance of the JSON
schema a framework asks for.

Evaluation libraries (Ragas through instructor's JSON mode, DeepEval) put the expected
JSON schema in the prompt and validate the reply against it. The stub judge finds that
schema and answers with the smallest instance that validates, so the whole pipeline can
run without a model. Pure standard library: the app's stub judge (app.genai.gateway)
imports it too, so stub runs through the app and runner tests answer the same way.
"""

from __future__ import annotations

import json
import re
from typing import Any

_MARKERS = ("json_schema:", "following schema as specified in JSON Schema:", "JSON schema:", "json schema:")


def find_schema(text: str) -> dict[str, Any] | None:
    for marker in _MARKERS:
        index = text.find(marker)
        if index < 0:
            continue
        start = text.find("{", index)
        if start < 0:
            continue
        try:
            schema, _ = json.JSONDecoder().raw_decode(text[start:])
        except ValueError:
            continue
        if isinstance(schema, dict) and ("properties" in schema or "type" in schema or "$defs" in schema):
            return schema
    return None


def instance(schema: dict[str, Any], root: dict[str, Any] | None = None, depth: int = 0) -> Any:
    root = root or schema
    if depth > 8:
        return None
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return instance((root.get("$defs") or root.get("definitions") or {}).get(name, {}), root, depth + 1)
    for key in ("anyOf", "oneOf", "allOf"):
        if schema.get(key):
            options = [s for s in schema[key] if s.get("type") != "null"] or schema[key]
            return instance(options[0], root, depth + 1)
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "string")
    if kind == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        return {name: instance(sub, root, depth + 1) for name, sub in props.items()}
    if kind == "array":
        return [instance(schema.get("items") or {"type": "string"}, root, depth + 1)]
    if kind == "integer":
        return max(1, int(schema.get("minimum", 1)))
    if kind == "number":
        return float(schema.get("maximum", 1.0)) if schema.get("maximum") is not None and schema.get("maximum") < 1 else 1.0
    if kind == "boolean":
        return True
    return "stub statement"


def answer(messages: list[dict[str, Any]]) -> str | None:
    """The stub reply for a structured-output request, or None if none was asked for."""
    text = "\n".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))
    schema = find_schema(text)
    return json.dumps(instance(schema)) if schema else None


def mentions_json(messages: list[dict[str, Any]]) -> bool:
    return bool(re.search(r"json", " ".join(str(m.get("content") or "") for m in messages if isinstance(m, dict)), re.I))
