"""AI-written tests cannot become confirmed defects on the AI's word; grounding gaps found in RUN-2026-000026."""
import json
from io import BytesIO

import pytest

from app.services.analysis.rules import FailureFacts, independent_evidence
from app.services.execution.actions import _match_text
from app.services.generation.validator import build_index, validate_test
from app.services.llm.client import shrink_image
from app.services.scope import Scope

BASE = "https://shop.example.com"


def facts(**kw) -> FailureFacts:
    return FailureFacts(**({"test_key": "TC-0372", "status": "FAILED", "error_type": "Assertion",
                            "failed_action": "assert_text", "error_message": "Expected element to contain text '1'"} | kw))


def test_independent_evidence_is_http_script_or_audit_never_the_tests_own_expectation():
    assert independent_evidence(facts()) == []
    assert independent_evidence(facts(network_failures=[{"method": "POST", "url": BASE + "/cart/add.js", "status": 500}]))
    assert independent_evidence(facts(console_errors=[{"type": "pageerror", "text": "TypeError: x is undefined"}]))
    assert independent_evidence(facts(failed_action="audit_accessibility", error_message="2 serious violations"))


def test_runtime_text_match_folds_whitespace_like_the_validator():
    """TC-0385: discovery saw the card text, the page shows the prices on their own lines."""
    page = "Add To Cart\nNovoFine 32G 4mm Pen Needles – 100 Count | Ultra-Thin\nRegular price\n$55.96 \nSale price\n$49.99"
    assert _match_text("NovoFine 32G 4mm Pen Needles - 100 Count | Ultra-Thin Regular price $55.96 Sale price $49.99", page)
    assert not _match_text("Regular price $60.00", page)
    assert _match_text("/sale price\\s+\\$49/", page)


def test_screenshots_are_shrunk_before_they_are_sent():
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (1366, 6000), "white").save(buf, "PNG")
    out, mime = shrink_image(buf.getvalue(), 768)
    im = Image.open(BytesIO(out))
    assert mime == "image/jpeg" and max(im.size) <= 768 and im.size[1] == 2 * im.size[0] - (im.size[1] % 2 and 1)
    assert len(out) < len(buf.getvalue())
    assert shrink_image(b"not an image") == (b"not an image", "image/png")


def test_low_detail_is_requested_for_screenshots(monkeypatch):
    import httpx

    from app.services.llm import client as llm_client

    sent = {}

    def handler(request):
        sent.update(json.loads(request.content))
        return httpx.Response(200, json={"model": "gpt-4o-mini", "choices": [{"message": {"content": "{}"}}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 2}})

    real = httpx.Client
    monkeypatch.setattr(llm_client.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    c = llm_client.LLMClient()
    c.provider, c.api_key, c.base_url, c.model, c.vision_model = "openai", "sk-test-123456789012345678901234", \
        "https://llm.test/v1", "gpt-4o-mini", "gpt-4o-mini"
    buf = BytesIO()
    from PIL import Image

    Image.new("RGB", (1366, 768), "white").save(buf, "PNG")
    c.complete_json("s", "u", image_png=buf.getvalue())
    image = sent["messages"][1]["content"][1]["image_url"]
    assert image["detail"] == "low" and image["url"].startswith("data:image/jpeg;base64,")


# ---------------- grounding ----------------
def _el(key, name, role, href=""):
    return {"element_key": key, "element_type": "link", "role": role, "accessible_name": name, "label": "", "text": name,
            "placeholder": "", "input_type": "", "href": href, "visible": True, "disabled": False, "form_key": "",
            "locators": [{"strategy": "role", "role": role, "value": name}]}


@pytest.fixture
def shop():
    # A slideshow revealed 'Slide 1 of 3' during discovery: new content elsewhere, not a change in the cart link.
    states = [{"effect": "reveal", "changes": [], "revealed_names": ["Slide 1 of 3"], "count_changes": {}}]
    page = {"states": states, "page_key": "P-001", "route": "/collections/4mm", "url": BASE + "/collections/4mm", "title": "4mm",
            "visible_text": "4mm 7 products Sort NovoFine 32G $49.99 1 review", "headings": [], "hidden_texts": [],
            "forms": [], "requires_auth": False, "status_code": 200, "page_kinds": ["catalog"],
            "elements": [_el("E-0971", "Cart", "link", BASE + "/cart"), _el("E-0352", "Search our store", "searchbox"),
                         _el("E-0353", "Search", "button")]}
    return {"pages": [page]}


def run(steps, shop):
    s = Scope(allowed_domains=["shop.example.com"])
    s._resolved_ok.add("shop.example.com")
    spec = {"title": "t", "expected_result": "works", "confidence": 0.9, "priority": "P1", "category": "functional",
            "steps": steps}
    return validate_test(json.loads(json.dumps(spec)), shop, s, BASE, indexes=build_index(shop))


def test_text_expected_in_an_element_must_have_been_seen_in_that_element(shop):
    """TC-0372: '1' appears on the page ('1 review'), but the cart link was only ever 'Cart'."""
    spec, rep = run([{"action": "goto", "value": "/collections/4mm"},
                   {"action": "assert_text", "value": "1",
                    "locator": {"strategy": "role", "role": "link", "value": "Cart", "element_ref": "E-0971"}}], shop)
    assert spec["steps"][1]["soft"] and any("never observed in 'Cart'" in i for i in rep.inferred_items)
    spec, _ = run([{"action": "goto", "value": "/collections/4mm"},
                   {"action": "assert_text", "value": "Cart",
                    "locator": {"strategy": "role", "role": "link", "value": "Cart", "element_ref": "E-0971"}}], shop)
    assert not spec["steps"][1].get("soft")


def test_url_never_observed_is_a_soft_expectation(shop):
    """TC-0374: the guessed '/search?q=Pen+Needles'; the store puts other parameters first."""
    steps = [{"action": "goto", "value": "/collections/4mm"},
             {"action": "fill", "value": "Pen Needles", "locator": {"strategy": "role", "role": "searchbox", "value": "Search our store"}},
             {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Search"}},
             {"action": "assert_url", "value": "/search?q=Pen+Needles"}]
    spec, rep = run(steps, shop)
    assert spec["steps"][3]["soft"] and any("expected URL '/search?q=Pen+Needles'" in i for i in rep.inferred_items)
    spec, _ = run([{"action": "goto", "value": "/collections/4mm"}, {"action": "assert_url", "value": "/collections/4mm"}], shop)
    assert not spec["steps"][1].get("soft")
