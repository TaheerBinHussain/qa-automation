"""Rule-based functional checks (client delivery, part 3): generated from what discovery saw, judged without AI; they
pass on a clean shop and catch each deliberate defect of the same shop served with bugs."""
import asyncio

import pytest

from tests.sites import ruleshop
from tests.sites.harness import serve

pytestmark = pytest.mark.browser


def _run_rule_tests(buggy: bool) -> dict[str, dict]:
    from app.services.discovery.crawler import Crawler, DiscoveryConfig
    from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.generation.heuristic import generate_heuristic
    from app.services.scope import Scope

    with serve(ruleshop.make(buggy)) as base:
        cfg = DiscoveryConfig(start_url=base + "/", allowed_domains=["127.0.0.1"], max_pages=10, capture_screenshots=False,
                              explore_interactions=False, use_sitemap=False, respect_robots=False)
        app_map = asyncio.run(Crawler(cfg).run())
        specs = [t for t in generate_heuristic(app_map, has_credentials=False) if "rule-check" in t.get("tags", [])]
        tests = [ExecutableTest(f"R{i}", f"R{i}", f"R{i}", 1, t["title"], "functional", "P1", t["steps"], {},
                                t["expected_result"], t["target_url"], False, False) for i, t in enumerate(specs)]
        results = []

        async def ev(*a):
            return {"artifact_id": "x", "kind": a[2]}

        async def sink(test, raw):
            results.append(raw)

        ctx = ExecutionContext("r", "RUN-T", base, Scope(["127.0.0.1"], allow_private=True),
                               ExecutionSettings(retries=0, workers=3, session_spacing_ms=0, trace_on_failure=False,
                                                 environment_type="staging"),
                               ev, sink, lambda: False)
        asyncio.run(PlaywrightAdapter().execute(tests, ctx))
    by_key = {r["test_id"]: r for r in results if r["is_final"]}
    titles = [t.title for t in tests]
    assert len(titles) == len(set(titles)), "every rule check needs its own title"
    return {t.title: by_key[t.test_key] for t in tests}


def _status(results: dict[str, dict], starts: str) -> list[str]:
    return [r["status"] for title, r in results.items() if title.startswith(starts)]


def test_rule_checks_pass_on_a_clean_shop_and_catch_each_defect_of_a_buggy_one():
    clean = _run_rule_tests(False)
    titles = list(clean)
    for kind in ("Sorting by 'Name (A to Z)'", "Sorting by 'Price (high to low)'", "Narrowing the price range",
                 "Add to cart on / (item 2 of 4)", "Each field of the", "Searching for", "Items on / show their own",
                 "'Home' links on", "The cart at /cart adds up"):
        assert any(t.startswith(kind) for t in titles), (kind, titles)
    wrong = {t: (r["status"], r.get("error_message", "")[:160]) for t, r in clean.items() if r["status"] != "PASSED"}
    assert not wrong, wrong  # no false defect on the clean shop
    cart = next(r for t, r in clean.items() if t.startswith("The cart at /cart adds up"))
    assert "verification" not in (cart.get("environment") or {}), cart.get("environment")  # judged, not skipped
    # a menu link that merely mentions "Add to Cart" is not an add-to-cart button (proof run 4)
    assert not any("item 5 of" in t or "of 5)" in t for t in titles), titles

    buggy = _run_rule_tests(True)
    failed = {t: r.get("error_message", "") for t, r in buggy.items() if r["status"] == "FAILED"}
    expect = {"Sorting by 'Name (A to Z)'": "did not change the order",
              "Narrowing the price range": "items costing more are still listed",
              "Add to cart on / (item 2 of 4)": "did nothing",
              "Add to cart on / (item 3 of 4)": "showed an error",
              "Each field of the": "wrong place",
              "Searching for": "found nothing",
              "Items on / show their own": "same picture",
              "'Home' links on": "does not lead to the start page",
              "The cart at /cart adds up": "do not add up"}
    for start, words in expect.items():
        hit = [m for t, m in failed.items() if t.startswith(start)]
        assert hit and words in hit[0], (start, hit, list(failed))
    # Items that work in the buggy shop still pass: a check fails only where the defect is.
    assert _status(buggy, "Add to cart on / (item 1 of 4)") == ["PASSED"]
    assert _status(buggy, "Add to cart on / (item 4 of 4)") == ["PASSED"]


def test_sort_intent_and_prices_are_read_in_common_formats():
    from app.services.execution.functional_rules import parse_price, sort_intent

    assert sort_intent("Name (A to Z)") == ("name", False) and sort_intent("Name (Z - A)") == ("name", True)
    assert sort_intent("Price (High - Low)") == ("price", True) and sort_intent("Price (low to high)") == ("price", False)
    assert sort_intent("Featured") is None and sort_intent("Course Name") is None
    assert parse_price("$1,234.50") == 1234.5 and parse_price("1.234,50 €") == 1234.5 and parse_price("Rs. 500") == 500


def test_rule_checks_and_goals_on_saucedemo_shaped_pages():
    """Proof run 1 (saucedemo problem_user): a login page whose only control is a submit input was a "dead end"; pages
    the app shows but the static host answers with 404 gave exploration no goals; six "Add to cart" checks collapsed
    into one as duplicates."""
    import asyncio

    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse
    from playwright.async_api import async_playwright

    from app.services.execution.functional_rules import check_not_stuck
    from app.services.generation.explorer import plan_goals
    from app.services.generation.validator import build_index, scenario_key

    app = FastAPI(docs_url=None)

    @app.get("/", response_class=HTMLResponse)
    def login():
        return "<html><body><form><input name='u'><input type='password' name='p'><input type='submit' value='Login'></form></body></html>"

    async def stuck(base):
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            p = await b.new_page()
            await p.goto(base + "/")
            r = await check_not_stuck(p)
            await b.close()
            return r

    with serve(app) as base:
        ok, msg, _ = asyncio.run(stuck(base))
    assert ok, msg
    page = {"route": "/inventory.html", "status_code": 404, "app_rendered": True, "requires_auth": True,
            "page_kinds": ["catalog"], "elements": [{"role": "button", "text": "Add to cart"}], "forms": [], "headings": []}
    assert [g.kind for g in plan_goals({"pages": [page]}, [], signed_in=True, data_allowed=True)] == ["cart", "detail", "signed_in"]
    steps = lambda css: [{"action": "goto", "value": "/inventory.html"},  # noqa: E731
                         {"action": "audit_add_to_cart", "locator": {"strategy": "css", "value": css}}]
    idx = build_index({"pages": []})
    assert scenario_key({}, steps("#add-backpack"), idx) != scenario_key({}, steps("#add-onesie"), idx)


def test_prices_people_pay_are_what_sorting_is_judged_by_and_a_link_that_opens_a_form_in_place_works():
    """RUN-2026-000068 (Zahrun): two false confirmed defects. A list sorted by sale price was "not in order" because
    the crossed-out regular prices were read; "Forgot password?" (#recover) was a "link to a missing section" although
    it opens the reset form in place. Both were also "confirmed" by verifiers that made the same mistake."""
    from playwright.async_api import async_playwright

    from app.services.execution import functional_rules as fr
    from app.services.execution.audits import audit_links
    from app.services.execution.verifiers import _price_tokens, verify_links, verify_price_filter, verify_sort
    from app.services.scope import Scope

    async def main(base, buggy):
        scope = Scope(["127.0.0.1"], allow_private=True)
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page()
            await page.goto(base + "/")
            cards = await page.evaluate(fr.ITEMS_JS, None)
            prices = [fr.parse_price(c["price"]) for c in cards]
            tokens = await _price_tokens(page)
            sort = await verify_sort(page, page.locator("#sort"), "Price (low to high)")
            await page.goto(base + "/")
            price_filter = await verify_price_filter(page, page.locator("#maxprice"))
            await page.goto(base + "/contact")
            ok, _, found = await audit_links(page, scope, None)
            form_still_closed = not await page.locator("#RecoverPasswordForm").is_visible()
            details = found | {"missing_anchors": [{"href": "#recover"}, {"href": "#nowhere"}]}
            links = {f["id"]: f["result"] for f in await verify_links(page, page.context, details, base + "/contact", scope)}
            await b.close()
        return prices, tokens, sort[0]["result"], price_filter[0]["result"], (ok, found), form_still_closed, links

    with serve(ruleshop.make(False)) as base:
        prices, tokens, sort, price_filter, audit, closed, links = asyncio.run(main(base, False))
    assert prices == [12.50, 8.25, 21.00, 5.75] and tokens == prices, (prices, tokens)  # never 45, 30, 25.50, 60
    assert sort == "disagreed" and price_filter == "disagreed"  # the verifiers read sale prices too: nothing to confirm
    assert audit[0] and not audit[1]["missing_anchors"], audit[1]["missing_anchors"]
    assert closed  # the audit leaves the page as it found it
    assert links == {"#recover": "disagreed", "#nowhere": "agreed"}, links

    with serve(ruleshop.make(True)) as base:  # a link that really leads nowhere is still found, and still confirmed
        _, _, sort, price_filter, audit, _, links = asyncio.run(main(base, True))
    assert [m["href"] for m in audit[1]["missing_anchors"]] == ["#nowhere"] and not audit[0]
    assert links["#nowhere"] == "agreed" and links["#recover"] == "disagreed"
    assert sort == "agreed" and price_filter == "agreed"  # the buggy shop ignores both: real defects stay confirmed
