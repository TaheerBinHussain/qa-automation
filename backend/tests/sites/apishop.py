"""Fixture: a shop like automationexercise.com. Prices are plain text ("Rs. 500"), "Add to cart" are links, unknown
addresses are redirected to the home page, and an "API list" page links to API endpoints: one answers JSON labelled
as text/html, one answers 405 with a browsable-API page.

Planted defect:
  1. an unknown address answers with the home page (no not-found page)
Must hold: the home page is never a "broken link"; the API endpoints are neither pages nor broken links; it is a shop.
"""
from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse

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


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return P(request, "Welcome to API Shop", "<p>Featured items</p>" + _cards())


@app.get("/products", response_class=HTMLResponse)
def products(request: Request):
    return P(request, "All products", _cards() + '<p id="added">Your cart is kept in the browser.</p>')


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
    return problems
