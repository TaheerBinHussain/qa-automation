"""API specification ingestion (OpenAPI 3 / Swagger 2 / Postman v2) and API test generation."""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlparse

import yaml

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def load_spec(filename: str, data: bytes) -> dict:
    text = data.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return yaml.safe_load(text) or {}


def _example_for(schema: dict | None, components: dict, depth: int = 0) -> Any:
    if not schema or depth > 4:
        return None
    if "$ref" in schema:
        name = schema["$ref"].split("/")[-1]
        return _example_for(components.get(name), components, depth + 1)
    if "example" in schema:
        return schema["example"]
    t = schema.get("type")
    if "enum" in schema:
        return schema["enum"][0]
    if t == "object" or "properties" in schema:
        return {k: _example_for(v, components, depth + 1) for k, v in (schema.get("properties") or {}).items()}
    if t == "array":
        return [_example_for(schema.get("items"), components, depth + 1)]
    if t == "integer":
        return schema.get("minimum", 1)
    if t == "number":
        return schema.get("minimum", 1.0)
    if t == "boolean":
        return True
    fmt = schema.get("format", "")
    if fmt == "email":
        return "{{unique.email}}"
    if fmt in ("date-time",):
        return "2030-01-15T10:00:00Z"
    if fmt == "date":
        return "2030-01-15"
    if fmt == "uuid":
        return "00000000-0000-4000-8000-000000000000"
    return "qa-test"


def extract_endpoints(spec: dict) -> dict:
    endpoints: list[dict] = []
    base_path = ""
    if "openapi" in spec or "swagger" in spec:
        if spec.get("servers"):
            base_path = urlparse(spec["servers"][0].get("url", "")).path.rstrip("/")
        elif spec.get("basePath"):
            base_path = spec["basePath"].rstrip("/")
        components = (spec.get("components") or {}).get("schemas") or spec.get("definitions") or {}
        for path, ops in (spec.get("paths") or {}).items():
            for method, op in (ops or {}).items():
                if method.upper() not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"} or not isinstance(op, dict):
                    continue
                params = (op.get("parameters") or []) + (ops.get("parameters") or [])
                req_path = [p for p in params if isinstance(p, dict) and p.get("in") == "path"]
                body_schema = None
                rb = op.get("requestBody") or {}
                content = rb.get("content") or {}
                if "application/json" in content:
                    body_schema = content["application/json"].get("schema")
                for p in params:
                    if isinstance(p, dict) and p.get("in") == "body":
                        body_schema = p.get("schema")
                responses = {str(k): (v or {}).get("description", "") for k, v in (op.get("responses") or {}).items()}
                endpoints.append({
                    "method": method.upper(), "path": base_path + path, "summary": op.get("summary") or op.get("operationId") or "",
                    "path_params": [{"name": p["name"], "example": p.get("example") or (p.get("schema") or {}).get("example")}
                                    for p in req_path],
                    "query_required": [p["name"] for p in params if isinstance(p, dict) and p.get("in") == "query" and p.get("required")],
                    "body_example": _example_for(body_schema, components) if body_schema else None,
                    "body_required": bool(rb.get("required")) or bool(body_schema and (body_schema.get("required") if isinstance(body_schema, dict) else False)),
                    "responses": responses, "secured": bool(op.get("security", spec.get("security"))),
                })
    elif "item" in spec and "info" in spec:  # Postman collection v2.x
        def walk(items: list) -> None:
            for it in items:
                if "item" in it:
                    walk(it["item"])
                    continue
                req = it.get("request") or {}
                url = req.get("url")
                raw = url.get("raw") if isinstance(url, dict) else url or ""
                path = "/" + "/".join(url.get("path", [])) if isinstance(url, dict) and url.get("path") else urlparse(
                    re.sub(r"\{\{[^}]+\}\}", "", raw)).path
                body = None
                if (req.get("body") or {}).get("mode") == "raw":
                    try:
                        body = json.loads(req["body"].get("raw") or "null")
                    except json.JSONDecodeError:
                        body = None
                endpoints.append({"method": (req.get("method") or "GET").upper(), "path": re.sub(r":(\w+)", r"{\1}", path),
                                  "summary": it.get("name", ""), "path_params": [], "query_required": [],
                                  "body_example": body, "body_required": body is not None, "responses": {}, "secured": False})
        walk(spec.get("item", []))
    return {"title": (spec.get("info") or {}).get("title", ""), "endpoints": endpoints[:500]}


def _concrete_path(ep: dict) -> str | None:
    path = ep["path"]
    for p in ep.get("path_params", []):
        if p.get("example") is None:
            return None
        path = path.replace("{" + p["name"] + "}", str(p["example"]))
    if "{" in path:
        return None
    return path


def _expected_success(ep: dict) -> int:
    codes = sorted(int(c) for c in ep.get("responses", {}) if c.isdigit() and 200 <= int(c) < 300)
    return codes[0] if codes else 200


def generate_api_tests(parsed: dict, requirement_ref: str) -> list[dict]:
    tests: list[dict] = []
    for ep in parsed.get("endpoints", []):
        path = _concrete_path(ep)
        if path is None or ep.get("query_required"):
            continue
        method = ep["method"]
        label = f"{method} {ep['path']}" + (f" — {ep['summary']}" if ep.get("summary") else "")
        src = {"type": "api_spec", "requirement_refs": [requirement_ref], "notes": label[:200]}
        if method in SAFE_METHODS:
            code = _expected_success(ep)
            tests.append({"title": f"API {method} {ep['path']} returns {code}", "category": "api", "priority": "P2",
                          "steps": [{"action": "api_request", "description": f"Call {method} {path}", "value": path,
                                     "method": method, "expect_status": code}],
                          "expected_result": f"HTTP {code} as documented in the API specification.", "target_url": path,
                          "risk": "Documented API behaviour is broken.", "source": src, "confidence": 0.7,
                          "requires_auth": ep.get("secured", False), "tags": ["api"]})
        else:
            bad_codes = sorted(int(c) for c in ep.get("responses", {}) if c.isdigit() and int(c) in (400, 422))
            if ep.get("body_required") and bad_codes:
                tests.append({"title": f"API {method} {ep['path']} rejects an empty body", "category": "api", "priority": "P2",
                              "steps": [{"action": "api_request", "description": f"Call {method} {path} with empty JSON",
                                         "value": path, "method": method, "body": {}, "expect_status": bad_codes[0]}],
                              "expected_result": f"HTTP {bad_codes[0]} validation error.", "target_url": path,
                              "risk": "Invalid payloads accepted by the API.", "source": src, "confidence": 0.65,
                              "requires_auth": ep.get("secured", False), "tags": ["api", "negative"],
                              "is_destructive": True})
            if ep.get("body_example") is not None:
                code = _expected_success(ep)
                tests.append({"title": f"API {method} {ep['path']} accepts a valid payload", "category": "api", "priority": "P2",
                              "steps": [{"action": "api_request", "description": f"Call {method} {path} with a documented example",
                                         "value": path, "method": method, "body": ep["body_example"], "expect_status": code}],
                              "expected_result": f"HTTP {code}.", "target_url": path, "risk": "Core API write path broken.",
                              "source": src, "confidence": 0.55, "requires_auth": ep.get("secured", False),
                              "tags": ["api", "mutating"], "is_destructive": True,
                              "inferred_items": ["Request body synthesized from the schema"]})
    return tests
