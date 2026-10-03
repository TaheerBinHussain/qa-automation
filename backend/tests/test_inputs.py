import io
import json
import zipfile

import pytest

from app.services.inputs.code_context import ZipRejected, analyze_zip
from app.services.inputs.manual_import import convert_step, parse_manual_tests
from app.services.inputs.openapi import extract_endpoints, generate_api_tests
from app.services.inputs.requirements import parse_requirements, parse_structured

SPEC = {
    "openapi": "3.0.0", "info": {"title": "Shop"}, "servers": [{"url": "https://api.example.com/v1"}],
    "paths": {
        "/products": {"get": {"responses": {"200": {"description": "ok"}}}},
        "/products/{id}": {"get": {"parameters": [{"name": "id", "in": "path", "example": 7}], "responses": {"200": {}}}},
        "/orders": {"post": {"requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Order"}}}},
                             "responses": {"201": {}, "422": {}}}},
    },
    "components": {"schemas": {"Order": {"type": "object", "properties": {"email": {"type": "string", "format": "email"}, "qty": {"type": "integer"}}}}},
}


def test_openapi_endpoints_and_tests():
    parsed = extract_endpoints(SPEC)
    assert {(e["method"], e["path"]) for e in parsed["endpoints"]} == {("GET", "/v1/products"), ("GET", "/v1/products/{id}"), ("POST", "/v1/orders")}
    tests = generate_api_tests(parsed, "DOC-1")
    titles = [t["title"] for t in tests]
    assert "API GET /v1/products/{id} returns 200" in titles
    post = [t for t in tests if "POST" in t["title"]]
    assert post and all(t["is_destructive"] for t in post)  # write operations disabled by default
    body = next(t for t in post if "valid payload" in t["title"])["steps"][0]["body"]
    assert body == {"email": "{{unique.email}}", "qty": 1}


def test_requirements_parsing():
    text = "# Login\nREQ-1: Users must log in with email.\n- Passwords must be at least 8 characters long\nAs a shopper, I want to save my cart so that I can buy later.\nGiven a cart When I refresh Then items remain\n"
    items = parse_requirements(text)["items"]
    types = {i["type"] for i in items}
    assert {"requirement", "user_story", "acceptance_criterion"} <= types
    assert any(i["ref"] == "REQ-1" for i in items)
    assert parse_structured("r.json", json.dumps([{"id": "A1", "text": "Must work"}]).encode())["items"][0]["ref"] == "A1"


def test_manual_step_conversion():
    assert convert_step("Go to /login")["action"] == "goto"
    s = convert_step("Enter 'bob@x.com' in Email field")
    assert s["action"] == "fill" and s["value"] == "bob@x.com" and s["locator"]["value"] == "Email"
    assert convert_step("Click 'Sign in'")["action"] == "click"
    assert convert_step("Verify 'Welcome' is displayed")["action"] == "assert_text"
    assert convert_step("Think about life")["inferred"] is True
    csv = "Title,Steps,Expected Result,Priority\nLogin,\"1. Go to /login\n2. Click 'Sign in'\",Shows 'Welcome',P1\n"
    tests = parse_manual_tests("t.csv", csv.encode())
    assert tests[0]["title"] == "Login" and tests[0]["steps"][-1]["action"] == "assert_text"


def _zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buf.getvalue()


def test_code_zip_context_and_safety():
    data = _zip({
        "app/routes.py": "@app.get('/items')\ndef x(): pass\n@app.post('/items')\n",
        "web/pages/account/settings.tsx": "<input name=\"email\" type=\"email\" required maxLength={50} />",
        "../evil.py": "@app.get('/evil')",
        "node_modules/x/index.js": "app.get('/ignored')",
    })
    r = analyze_zip(data)
    paths = {x["path"] for x in r["routes"]}
    assert "/items" in paths and "/account/settings" in paths
    assert "/evil" not in paths and "/ignored" not in paths
    assert any(f["name"] == "email" and f.get("required") for f in r["fields"])
    with pytest.raises(ZipRejected):
        analyze_zip(b"not a zip")


def test_manual_table_format_with_conditions():
    csv = ("Test Condition,Test Case,Input,Expected Result\n"
           "Verify login with valid credentials,Valid login,\"Email: ali@gmail.com, Password: 123456\",User successfully logs in\n"
           ",Wrong password,Correct email + wrong password,Show \"Invalid password\"\n")
    tests = parse_manual_tests("cases.csv", csv.encode())
    assert [t["title"] for t in tests] == ["Valid login", "Wrong password"]
    assert all(t["test_condition"] == "Verify login with valid credentials" for t in tests)  # carried down merged cells
    assert tests[0]["test_data"]["input"].startswith("Email: ali@gmail.com")
    assert all("needs_conversion" in t["tags"] for t in tests)
