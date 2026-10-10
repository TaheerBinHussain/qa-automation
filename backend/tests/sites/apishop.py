"""Fixture: a shop like automationexercise.com. Prices are plain text ("Rs. 500"), "Add to cart" are links, unknown
addresses are redirected to the home page, and an "API list" page links to API endpoints: one answers JSON labelled
as text/html, one answers 405 with a browsable-API page.

Planted defect:
  1. an unknown address answers with the home page (no not-found page)
Must hold: the home page is never a "broken link"; the API endpoints are neither pages nor broken links; it is a shop.
"""
from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from tests.sites.harness import Expect, Planted
from tests.sites.kit import make_app, page

SITE = "API Shop"
NAV = [("/", "Home"), ("/products", "Products"), ("/api_list", "APIs")]
app = make_app(SITE)
ITEMS = [("Blue Top", 500), ("Men Tshirt", 400), ("Sleeveless Dress", 1000)]


def P(request, title, body):
    return page(request, title, body, nav=NAV, site=SITE)


def _cards():
    return "".join(f'<div class="card"><h2>Rs. {price}</h2><p>{name}</p><a href="/products#added" class="btn">Add to cart</a></div>'
                   for name, price in ITEMS)


# A strip whose visible items change by themselves (a carousel), a button that does nothing, and an accordion link
# that opens a hidden panel (like automationexercise's category sidebar).
_LIVELY = """<div id="strip">""" + "".join(f'<span class="feat" style="display:none">Featured item</span> ' for _ in range(6)) + \
    """</div><button type="button" id="continue-shopping">Continue Shopping</button>
<p style="height:900px">Categories below.</p>
<a href="#Kids" data-toggle="collapse" id="kids-toggle" onclick="var k=document.getElementById('Kids');k.style.display=k.style.display==='block'?'none':'block'">Kids</a>
<div id="Kids" class="collapse" style="display:none"><a href="/products">Kids tops</a></div>
<div id="hero"><a href="#hero" data-slide="prev" class="carousel-control">Previous</a><p>Summer sale</p></div>
<button type="button" id="contact-open" onclick="document.getElementById('contact').style.display='block'">Contact</button>
<div id="contact" role="dialog" style="display:none;position:fixed;top:20%;left:20%;background:#fff;padding:16px;border:1px solid #333">
  <button type="button" aria-label="Close" onclick="this.parentNode.style.display='none'">Close</button>
  <p>Write to us</p><button type="button" onclick="this.parentNode.style.display='none'">Close</button></div>
<div id="login-dialog" role="dialog" style="display:none"><button type="button">Close</button></div>
<script>let tick = 0; setInterval(() => { tick++; document.querySelectorAll('.feat').forEach((e, i) =>
  e.style.display = i <= tick % 6 ? 'inline' : 'none'); }, 500);</script>"""


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return P(request, "Welcome to API Shop", "<p>Featured items</p>" + _cards() + _LIVELY)


_PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                     "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


@app.get("/guarded.png")
def guarded(request: Request):
    # Fails inside the page, loads when fetched directly: the two ways disagree, so it can only be a "possible issue".
    if request.headers.get("referer"):
        return Response(status_code=404)
    return Response(_PNG, media_type="image/png")


@app.get("/products", response_class=HTMLResponse)
def products(request: Request):
    return P(request, "All products", _cards() + '<img src="/guarded.png" alt="Store front" width="40" height="40">'
                                                 '<p id="added">Your cart is kept in the browser.</p>')


@app.get("/api_list", response_class=HTMLResponse)
def api_list(request: Request):
    return P(request, "APIs for practice", '<ul><li><a href="/api/productsList">GET all products</a></li>'
                                           '<li><a href="/api/createAccount">POST to create an account</a></li></ul>')


@app.get("/api/productsList", response_class=HTMLResponse)
def products_list():
    # JSON, but labelled text/html (as the real site does).
    return HTMLResponse('{"responseCode": 200, "products": [{"id": 1, "name": "Blue Top", "price": "Rs. 500"}]}')


@app.get("/api/createAccount", response_class=HTMLResponse)
def create_account():
    links = "".join(f'<a href="/api_list">link {i}</a> ' for i in range(8))
    return HTMLResponse(f"<html><head><title>Create Account – REST framework</title></head><body><h1>Create Account</h1>"
                        f"<p>HTTP 405 Method Not Allowed</p><button>OPTIONS</button>{links}</body></html>", status_code=405)


@app.get("/{rest:path}")
def unknown(rest: str):
    return RedirectResponse("/", status_code=302)  # planted: no not-found page


RUN = {}
EXPECT = Expect(defects=[Planted("text", "not-found page")], verdicts=("ready", "caution", "blocked"))


def extra_checks(run) -> list[str]:
    routes = [p["route"] for p in run.app_map["pages"]]
    problems = [f"an API endpoint was mapped as a page: {r}" for r in routes if r.startswith("/api/")]
    if not run.app_map.get("site", {}).get("has_store"):
        problems.append(f"a shop with prices and Add to cart links was not recognised: {run.app_map.get('site')}")
    problems += [f"false broken link: {f['key']}" for f in run.insights["key_findings"] if f["key"].startswith("links|")]
    titles = [sp["title"] for sp in run.specs]
    problems += [f"a carousel's own changes taken for a filter: {t}" for t in titles if "filters the list" in t]
    problems += [f"an accordion toggle taken for a scroll link: {t}" for t in titles if "scrolls to the #Kids" in t]
    problems += [f"a carousel control or a section already in view taken for a scroll link: {t}" for t in titles
                 if "scrolls to the #hero" in t]
    # Independent confirmation: the image that fails only inside the page is never a confirmed defect.
    problems += [f"an unconfirmed failure became a defect: {f['key']}" for f in run.insights["key_findings"]
                 if "guarded.png" in f["key"]]
    unconfirmed = [r for r in run.rows if r["bucket"] == "possible_issue" and "/products" in (r.get("url") or "")]
    if not any("did not reproduce" in str((r.get("verification") or {})) or
               (r.get("verification") or {}).get("independent") == "disagreed" for r in unconfirmed):
        problems.append(f"the image failing only inside the page should be a possible issue: "
                        f"{[(r['title'], r['bucket'], r.get('verification')) for r in run.rows if 'images' in r['title'].lower()]}")
    return problems
