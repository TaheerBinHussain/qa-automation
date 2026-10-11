"""Independent verifiers (final goal, part A). Every false confirmed defect of the proof runs RUN-52..57 is recreated here
as the original check reported it, and the verifier, which looks a different way, must refuse to confirm it. Real defects
of the same kinds must still be confirmed. The specific fixes made after those runs are not what is tested here."""
import asyncio

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response

from tests.sites.harness import serve

pytestmark = pytest.mark.browser


def _site() -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None)
    shell = "<html><head><title>Academy | Online Training</title></head><body><div id='app'></div><script>%s</script></body></html>"

    @app.get("/login", response_class=HTMLResponse)
    def login():  # RUN-52: the only control is an <input type=submit>
        return "<html><body><form><input name='u'><input type='password' name='p'><input type='submit' value='Login'></form></body></html>"

    @app.get("/island", response_class=HTMLResponse)
    def island():  # a real dead end: nothing the keyboard can reach
        return "<html><body><h1>Thank you</h1><p>Your request was received.</p></body></html>"

    @app.get("/spa", response_class=HTMLResponse)
    def spa_home():  # RUN-54: every address is sent with one <title>; the real one is set by script
        return shell % "document.title = 'Home'; app.innerHTML = '<h1>Welcome</h1>';"

    @app.get("/spa/consulting", response_class=HTMLResponse)
    def spa_consulting():
        return shell % "document.title = 'Consulting'; app.innerHTML = '<h1>Consulting</h1>';"

    @app.get("/shop", response_class=HTMLResponse)
    def shop():  # RUN-55: a menu link whose name contains "Add to Cart"; a product list that is not a cart
        return """<html><head><title>Products</title></head><body><nav><a id="menu" href="/shop/auth">Ecommerce - Login, Add to Cart, Submit order</a></nav>
          <h1>Products</h1><div class="card"><h3>Phone</h3><span>$10.00</span></div><div class="card"><h3>Case</h3><span>$5.00</span></div>
          <p>Items in cart: <span class="cart-badge">0</span></p>
          <button id="dead">Add to cart</button><button id="live" onclick="document.querySelector('.cart-badge').textContent = '1'">Add to cart</button>
          </body></html>"""

    @app.get("/shop/auth", response_class=HTMLResponse)
    def shop_auth():
        return "<html><body><h1>Sign in</h1></body></html>"

    @app.get("/post", response_class=HTMLResponse)
    def post():  # RUN-56: share links
        return """<html><body><h1>Post</h1><a href="mailto:?subject=Shared%20post&body=https%3A%2F%2Fx">Email</a>
          <a href="#print?share=print&nb=1">Print</a><a href="#nothere">Jump</a><a href="/gone">Old page</a>
          <a href="mailto:not an address">Write</a></body></html>"""

    @app.get("/gone")
    def gone():
        return Response("gone", status_code=410)

    @app.get("/a11y", response_class=HTMLResponse)
    def a11y():  # real accessibility defects, for the direct-read verifiers
        return """<html><head><meta name="viewport" content="width=device-width, maximum-scale=1"></head><body style="background:#fff">
          <p id="grey" style="color:#aaa">Low contrast text</p><p id="ok" style="color:#111">Fine text</p>
          <input id="nolabel"><label for="named">Name</label><input id="named">
          <button id="icon"><svg width="10" height="10"></svg></button><button id="text">Save</button>
          <img id="noalt" src="/x.png"><img id="alt" src="/x.png" alt="Logo"></body></html>"""

    @app.get("/wide", response_class=HTMLResponse)
    def wide():
        return "<html><head><meta name='viewport' content='width=device-width'></head><body><div style='width:900px'>wide block</div></body></html>"

    @app.get("/narrow", response_class=HTMLResponse)
    def narrow():
        return "<html><head><meta name='viewport' content='width=device-width'></head><body><p>fits</p></body></html>"

    @app.get("/headers", response_class=HTMLResponse)
    def headers(request: Request):
        return HTMLResponse("<html><body><h1>ok</h1></body></html>",
                            headers={"X-Content-Type-Options": "nosniff"} if request.query_params.get("safe") else {})

    return app


def _run(coro_factory):
    from playwright.async_api import async_playwright

    async def main(base):
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            ctx = await b.new_context(viewport={"width": 375, "height": 700})
            page = await ctx.new_page()
            try:
                return await coro_factory(base, page, ctx)
            finally:
                await b.close()

    with serve(_site()) as base:
        return asyncio.run(main(base))


def _one(findings, fid=None):
    return next(f for f in findings if fid is None or f["id"] == fid)["result"]


def test_every_false_defect_of_the_proof_runs_is_refused_by_its_verifier():
    from app.services.execution import verifiers as vf
    from app.services.scope import Scope

    async def go(base, page, ctx):
        scope = Scope(["127.0.0.1"], allow_private=True)
        out = {}
        # RUN-52 #1: "Login with valid credentials" typed an unset credential placeholder.
        steps = [{"action": "goto", "value": "/login"}, {"action": "fill", "value": "{{credential.username}}"},
                 {"action": "fill", "value": "{{credential.password}}"}, {"action": "assert_hidden"}]
        out["empty_login"] = vf.empty_inputs(steps, ["/login", "", "", ""])
        # RUN-52 #2: "/ offers no link or button" on a login page whose only control is a submit input.
        await page.goto(base + "/login")
        out["dead_end"] = await vf.verify_not_stuck(page, "The page offers no link or button to go anywhere else (a dead end)")
        # RUN-54 #3-4: the home page and /consulting "show the not-found page" (same <title> before scripts run).
        soft = {"broken": [{"href": base + "/spa", "status": "200 but shows the not-found page"},
                           {"href": base + "/spa/consulting", "status": "200 but shows the not-found page"}]}
        out["soft404"] = await vf.verify_links(page, ctx, soft, base + "/spa", scope)
        # RUN-55 #5: "Add to cart did nothing" on a menu link that mentions Add to Cart.
        await page.goto(base + "/shop")
        out["menu_link"] = await vf.verify_add_to_cart(page, page.locator("#menu"), "'Ecommerce - Login' did nothing: the cart count stayed the same")
        # RUN-55 #6: "the cart does not add up" on a product list.
        await page.goto(base + "/shop")
        out["not_a_cart"] = await vf.verify_cart_totals(page)
        # RUN-56 #7-14: four "#print?share=print" and four "mailto:?subject=" share links reported broken.
        share = {"missing_anchors": [{"href": "#print?share=print&nb=1"}],
                 "malformed": [{"href": "mailto:?subject=Shared%20post&body=https%3A%2F%2Fx", "problem": "invalid email address"}]}
        out["share"] = await vf.verify_links(page, ctx, share, base + "/post", scope)
        return out

    r = _run(go)
    assert "was empty" in r["empty_login"]
    assert _one(r["dead_end"]) == "disagreed"
    assert [f["result"] for f in r["soft404"]] == ["disagreed", "disagreed"]
    assert _one(r["menu_link"]) == "disagreed" and "link to another page" in r["menu_link"][0]["method"]
    assert _one(r["not_a_cart"]) == "disagreed"
    assert [f["result"] for f in r["share"]] == ["disagreed", "disagreed"]


def test_real_defects_of_the_same_kinds_are_still_confirmed():
    from app.services.execution import verifiers as vf
    from app.services.scope import Scope

    async def go(base, page, ctx):
        scope = Scope(["127.0.0.1"], allow_private=True)
        out = {}
        await page.goto(base + "/island")
        out["dead_end"] = await vf.verify_not_stuck(page, "The page offers no link or button to go anywhere else (a dead end)")
        await page.goto(base + "/shop")
        out["dead_button"] = await vf.verify_add_to_cart(page, page.locator("#dead"), "'Add to cart' did nothing: the cart count stayed the same")
        await page.goto(base + "/shop")
        out["live_button"] = await vf.verify_add_to_cart(page, page.locator("#live"), "'Add to cart' did nothing: the cart count stayed the same")
        links = {"broken": [{"href": base + "/gone", "status": 410}], "missing_anchors": [{"href": "#nothere"}],
                 "malformed": [{"href": "mailto:not an address"}]}
        out["links"] = await vf.verify_links(page, ctx, links, base + "/post", scope)
        await page.goto(base + "/a11y")
        v = lambda rule, *targets: {"id": rule, "impact": "serious", "samples": [{"target": t} for t in targets]}  # noqa: E731
        out["a11y_bad"] = await vf.verify_accessibility(page, {"violations": [v("color-contrast", "#grey"), v("label", "#nolabel"),
                                                                              v("button-name", "#icon"), v("image-alt", "#noalt"),
                                                                              v("meta-viewport", "meta"), v("aria-roles", "#x")]})
        out["a11y_good"] = await vf.verify_accessibility(page, {"violations": [v("color-contrast", "#ok"), v("label", "#named"),
                                                                               v("button-name", "#text"), v("image-alt", "#alt")]})
        await page.goto(base + "/wide")
        out["wide"] = await vf.verify_layout(page)
        await page.goto(base + "/narrow")
        out["narrow"] = await vf.verify_layout(page)
        await page.goto(base + "/headers")
        out["no_header"] = await vf.verify_security(page, ctx, {"required_issues": ["Missing X-Content-Type-Options: nosniff"]}, base + "/headers")
        out["has_header"] = await vf.verify_security(page, ctx, {"required_issues": ["Missing X-Content-Type-Options: nosniff"]}, base + "/headers?safe=1")
        return out

    r = _run(go)
    assert _one(r["dead_end"]) == "agreed" and _one(r["dead_button"]) == "agreed" and _one(r["live_button"]) == "disagreed"
    assert [f["result"] for f in r["links"]] == ["agreed", "agreed", "agreed"], r["links"]
    assert [f["result"] for f in r["a11y_bad"]] == ["agreed"] * 5 + ["no_verifier"], r["a11y_bad"]
    assert [f["result"] for f in r["a11y_good"]] == ["disagreed"] * 4, r["a11y_good"]
    assert _one(r["wide"]) == "agreed" and _one(r["narrow"]) == "disagreed"
    assert _one(r["no_header"]) == "agreed" and _one(r["has_header"]) == "disagreed"


def test_only_verified_findings_are_confirmed_and_the_rest_are_possible_issues():
    from app.services.reports.summary import DEFECT, POSSIBLE, defect_causes, outcome_bucket, possible_issues

    base = {"status": "FAILED", "ai": {"bucket": DEFECT}, "test_id": "T1", "title": "Accessibility scan", "priority": "P1"}
    assert outcome_bucket(base) == POSSIBLE  # never verified: not a confirmed defect
    assert outcome_bucket(base | {"verification": {"independent": "no_verifier"}}) == POSSIBLE
    assert outcome_bucket(base | {"verification": {"independent": "disagreed"}}) == POSSIBLE
    assert outcome_bucket(base | {"verification": {"independent": "agreed"}}) == DEFECT
    assert outcome_bucket(base | {"review": {"decision": "defect"}}) == DEFECT  # a person's decision stands
    mixed = base | {"bucket": DEFECT, "audit": {"type": "accessibility", "violations": [
        {"id": "label", "help": "Form elements must have labels", "samples": [{"target": "#a"}]},
        {"id": "aria-roles", "help": "ARIA roles must be valid", "samples": [{"target": "#b"}]}]},
        "verification": {"independent": "agreed", "findings": [{"id": "label", "result": "agreed", "method": "tree"},
                                                               {"id": "aria-roles", "result": "no_verifier", "method": "none"}]}}
    assert [k for k, _ in defect_causes(mixed)] == ["a11y|label|#a"]
    poss = possible_issues([mixed, base | {"bucket": POSSIBLE, "verification": {"independent": "disagreed", "method": "m",
                                                                               "findings": [{"id": "*", "result": "disagreed", "method": "m"}]}}])
    assert [p["what"] for p in poss][0] == "ARIA roles must be valid" and len(poss) == 2
    assert all(p["reason"].startswith("Not verified") for p in poss)


def test_a_pass_needs_evidence_of_what_its_title_says():
    """Final goal, part B. (The fixture harness applies the same rule to every pass of every fixture site.)"""
    from app.services.execution.verification import pass_evidence

    goto = {"action": "goto", "value": "/cart"}
    see = {"action": "assert_visible", "locator": {"strategy": "text", "value": "Checkout"}}
    ok = [{"status": "passed", "step_index": 1, "url": "http://x.test/cart"},
          {"status": "passed", "step_index": 2, "url": "http://x.test/cart", "observed": "button 'Checkout' is shown"}]
    ev, gap = pass_evidence("The 'Checkout' button is shown on /cart", [goto, see], ok)
    assert gap == "" and ev[0]["observed"] == "button 'Checkout' is shown" and ev[0]["check"] == "assert_visible"
    # nothing observed: no evidence at all
    assert pass_evidence("Cart opens", [goto], ok[:1]) == ([], "it recorded no evidence of what it checked")
    assert pass_evidence("Cart opens", [goto, see], [ok[0], {**ok[1], "observed": ""}])[1].startswith("it recorded no evidence")
    # the title names something no step looked at, or a page the test never reached
    assert "names 'pay now'" in pass_evidence("The 'Pay now' button is shown on /cart", [goto, see], ok)[1]
    assert "never reached" in pass_evidence("The 'Checkout' button is shown on /basket", [goto, see], ok)[1]
    # an address check that ended on a blank page, and a rule check that had nothing to judge, are not evidence
    blank = [{"action": "assert_url", "value": "/x"}], [{"status": "passed", "step_index": 1, "observed": "about:blank"}]
    assert pass_evidence("Link leads on", *blank)[0] == []
    rule = [{"action": "audit_sort"}], [{"status": "passed", "step_index": 1, "observed": "sorted", "details": {"not_judged": "no list"}}]
    assert pass_evidence("Sorting works", *rule)[0] == []


def test_a_pass_with_only_page_loaded_on_record_is_not_checked():
    """Final round 1 (coffee-cart, "panel can be closed with x"): the test's own check left nothing on record, and the
    pass stood on HTTP 200 and "no script error". A page load that expects a status is evidence (the not-found test)."""
    from app.services.execution.verification import pass_evidence

    steps = [{"action": "goto", "value": "/"}, {"action": "click", "locator": {"strategy": "text", "value": "x"}},
             {"action": "assert_hidden", "locator": {"strategy": "text", "value": "Promotion"}},
             {"action": "assert_http_ok"}, {"action": "assert_no_console_errors"}]
    res = [{"status": "passed", "step_index": i + 1, "url": "http://x.test/"} for i in range(5)]
    res[3]["observed"], res[4]["observed"] = "HTTP 200", "no script error reported by the browser"
    assert "left no record" in pass_evidence("The panel can be closed", steps, res)[1]
    res[2]["observed"] = "text 'Promotion' is not shown"
    ev, gap = pass_evidence("The panel can be closed", steps, res)
    assert gap == "" and ev[0]["check"] == "assert_hidden"
    # smoke-only tests (page loads) stay passes on their smoke evidence
    assert pass_evidence("Page loads", steps[:1] + steps[3:], [res[0]] + res[3:])[1] == ""
    nf = [{"action": "goto", "value": "/nope", "expect_status": 404}, {"action": "assert_not_text", "value": "traceback"}]
    nres = [{"status": "passed", "step_index": 1, "url": "http://x.test/nope", "observed": "HTTP 404 for http://x.test/nope"},
            {"status": "passed", "step_index": 2, "observed": "the page does not show 'traceback'"}]
    ev, gap = pass_evidence("Unknown URL shows a not-found page", nf, nres)
    assert gap == "" and ev[0]["check"] == "goto" and ev[0]["observed"].startswith("HTTP 404")
