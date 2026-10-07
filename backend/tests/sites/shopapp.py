"""Fixture: a single-page shop like saucedemo.com. The static host answers every app page with HTTP 404 and the same
HTML shell; the app checks the session in the browser (localStorage) and sends signed-out visitors back to the login
screen. The cart is an icon link without href; checkout is reached only by buttons and by completing a form step.
Fonts/styles and a UI script come from another host (a CDN) that is not on the project's allowlist.

The project supplies a test account (form login). Planted defects:
  1. every app page answers HTTP 404 when opened directly (one hosting finding, Low)
  2. /checkout-step-one.html  the postal code field has no label (axe label)
Must hold: discovery finds the cart and all checkout steps, marks the app pages as needing login, loads the CDN files
(no "ShopUI is not defined" error), and no test is a test issue.
"""
import socket
import threading
import time

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from tests.sites.harness import Expect, Planted
from tests.sites.kit import make_app

SITE = "Shopapp"
USER, PASSWORD = "standard_user", "Fixture-S3cret!pw"
APP_ROUTES = ["/inventory.html", "/cart.html", "/checkout-step-one.html", "/checkout-step-two.html", "/checkout-complete.html",
              "/address.html"]
app = make_app(SITE)
CDN = {"base": ""}

SHELL = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Shopapp</title>
<meta name="description" content="Shopapp: a small demo shop used as a QA fixture.">
<link rel="stylesheet" href="__CDN__/ui.css"><script src="__CDN__/ui.js"></script>
<style>body{font-family:sans-serif;margin:0;color:#111;background:#fff}header,footer,main{padding:12px 16px}
header{display:flex;gap:12px;align-items:center;border-bottom:1px solid #ccc}.cart{display:inline-block;width:32px;height:32px;
cursor:pointer;background:#333;border-radius:4px}button{padding:8px 12px}label{display:block;margin-top:8px}
footer{border-top:1px solid #ccc;display:flex;gap:12px}</style></head>
<body><header><button type="button" id="menu">Menu</button><span id="brand">Shopapp</span>
<a class="cart" data-test="shopping-cart-link"></a></header><main id="main"></main>
<footer><a href="https://example.com/twitter">Twitter</a><a href="https://example.com/facebook">Facebook</a>
<a href="https://example.com/linkedin">LinkedIn</a></footer>
<script>
ShopUI.init();
const go = (p) => { location.href = p; };
const authed = localStorage.getItem('session') === 'ok';
const path = location.pathname;
const main = document.getElementById('main');
document.querySelector('.cart').addEventListener('click', () => go('/cart.html'));
document.getElementById('menu').onclick = () => document.getElementById('brand').classList.toggle('open');
const cart = () => JSON.parse(localStorage.getItem('cart') || '[]');
const views = {
  '/': () => `<h1>Sign in</h1><form id="login"><label for="user-name">Username</label><input id="user-name" name="user-name">
    <label for="password">Password</label><input id="password" name="password" type="password">
    <p id="err" role="alert"></p><button type="submit" id="login-button">Login</button></form>`,
  '/inventory.html': () => `<h1>Products</h1><p id="badge">${cart().length ? 'Cart, ' + cart().length + ' items' : 'Cart, empty'}</p>
    <button type="button" id="reset">Reset App State</button> <button type="button" id="edit-address">Edit address</button><ul>${['Backpack', 'Bike Light', 'Onesie'].map((n, i) =>
    `<li><span>${n}</span> <button type="button" data-item="${i}" class="add">Add to cart</button></li>`).join('')}</ul>`,
  '/cart.html': () => `<h1>Your cart</h1><p>${cart().length} item(s)</p>
    <button type="button" id="continue-shopping">Continue shopping</button> <button type="button" id="checkout">Checkout</button>`,
  '/checkout-step-one.html': () => `<h1>Your information</h1><form id="info"><label for="first-name">First name</label>
    <input id="first-name" name="firstName"><label for="last-name">Last name</label><input id="last-name" name="lastName">
    <span>Zip/Postal Code</span><input id="postal-code" name="postalCode">
    <p id="err" role="alert"></p><button id="cancel-info">Cancel</button>
    <input type="submit" id="continue" value="Continue"></form>`,
  '/checkout-step-two.html': () => `<h1>Overview</h1><p>Payment: test card. Total: $29.99</p>
    <button type="button" id="cancel">Cancel</button> <button type="button" id="finish">Finish</button>`,
  '/checkout-complete.html': () => `<h1>Thank you for your order</h1><button type="button" id="back-home">Back home</button>`,
  // Planted (like saucedemo problem_user): typing in Street overwrites City, so a filled-in form says "Street is required".
  '/address.html': () => `<h1>Delivery address</h1><form id="addr"><label for="city">City</label><input id="city" name="city">
    <label for="street">Street</label><input id="street" name="street"><p id="addr-err" role="alert"></p>
    <input type="submit" id="save-address" value="Save address"></form>`,
};
if (path !== '/' && !authed) {
  location.replace('/');
} else {
  main.innerHTML = (views[path] || views['/'])();
  const on = (id, f) => { const e = document.getElementById(id); if (e) e.onclick = f; };
  const login = document.getElementById('login');
  if (login) login.onsubmit = (e) => { e.preventDefault();
    const ok = document.getElementById('user-name').value === '__USER__' && document.getElementById('password').value === '__PW__';
    if (!ok) { document.getElementById('err').textContent = 'Username and password do not match'; return; }
    localStorage.setItem('session', 'ok'); go('/inventory.html'); };
  document.querySelectorAll('.add').forEach(b => b.onclick = () => {
    localStorage.setItem('cart', JSON.stringify(cart().concat([b.dataset.item]))); b.textContent = 'Remove';
    document.getElementById('badge').textContent = 'Cart, ' + cart().length + ' items'; });
  on('continue-shopping', () => go('/inventory.html'));
  on('cancel-info', (e) => { e.preventDefault(); go('/cart.html'); });
  on('reset', () => { localStorage.removeItem('cart'); document.getElementById('badge').textContent = 'Cart, empty'; });
  on('checkout', () => go('/checkout-step-one.html'));
  const info = document.getElementById('info');
  if (info) info.onsubmit = (e) => { e.preventDefault();
    if (!document.getElementById('first-name').value) { document.getElementById('err').textContent = 'First name is required'; return; }
    go('/checkout-step-two.html'); };
  on('cancel', () => go('/inventory.html'));
  on('finish', () => go('/checkout-complete.html'));
  on('back-home', () => go('/inventory.html'));
  on('edit-address', () => go('/address.html'));
  const street = document.getElementById('street');
  if (street) street.oninput = () => { document.getElementById('city').value = street.value; street.value = ''; };
  const addr = document.getElementById('addr');
  if (addr) addr.onsubmit = (e) => { e.preventDefault();
    if (!street.value) { document.getElementById('addr-err').textContent = 'Error: Street is required'; return; }
    go('/inventory.html'); };
}
</script></body></html>"""


def _shell() -> str:
    return SHELL.replace("__CDN__", CDN["base"]).replace("__USER__", USER).replace("__PW__", PASSWORD)


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return HTMLResponse(_shell())


for _route in APP_ROUTES:
    # The static host knows only index.html: every other address is "not found", with the app's shell as the body.
    app.add_api_route(_route, lambda: HTMLResponse(_shell(), status_code=404), methods=["GET"],
                      response_class=HTMLResponse)


cdn = FastAPI()


@cdn.get("/ui.css")
def ui_css():
    return Response("#brand{font-weight:bold}", media_type="text/css")


@cdn.get("/ui.js")
def ui_js():
    return Response("window.ShopUI = { init() { document.documentElement.dataset.ui = 'ready'; } };",
                    media_type="application/javascript")


def _start_cdn() -> str:
    """The CDN on another loopback address (127.0.0.2): a host outside the project's allowlist."""
    if CDN["base"]:
        return CDN["base"]
    import uvicorn

    s = socket.socket()
    s.bind(("127.0.0.2", 0))
    port = s.getsockname()[1]
    s.close()
    server = uvicorn.Server(uvicorn.Config(cdn, host="127.0.0.2", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    CDN["base"] = f"http://127.0.0.2:{port}"
    return CDN["base"]


@app.get("/favicon.ico", response_class=PlainTextResponse)
def favicon():
    return PlainTextResponse("", status_code=204)


def RUN(base: str) -> dict:
    from app.services.execution.browser import AuthConfig

    _start_cdn()
    return {"auth": AuthConfig(auth_type="form_login", username=USER, password=PASSWORD, login_url=base + "/",
                               success_url_contains="/inventory"),
            "has_credentials": True}


EXPECT = Expect(defects=[Planted("http", "rendered"), Planted("a11y", "label", "/checkout-step-one.html"),
                         Planted("text", "not rejected as incomplete", "/address.html"),
                         # the same planted defect, found by the rule check that types into every field
                         Planted("text", "keeps what is typed", "/address.html")],
                verdicts=("ready", "caution", "blocked"))


def extra_checks(run) -> list[str]:
    pages = {p["route"]: p for p in run.app_map["pages"]}
    problems = [f"discovery did not find {r}" for r in APP_ROUTES if r not in pages]
    problems += [f"{r} should need a login (the app sends signed-out visitors to the login screen)"
                 for r in APP_ROUTES if r in pages and not pages[r].get("requires_auth")]
    problems += [f"{r} answered 404 but shows the app: should be marked app_rendered"
                 for r in APP_ROUTES if r in pages and not pages[r].get("app_rendered")]
    if not any(h["host"] == "127.0.0.2" for h in run.app_map.get("asset_hosts_auto_allowed", [])):
        problems.append(f"CDN files were not loaded automatically: {run.app_map.get('blocked_hosts')}")
    problems += [f"{r['test_id']} {r['title']} became a test issue: {r['error_message'][:150]}" for r in run.rows
                 if r["bucket"] == "test_issue"]
    from urllib.parse import urlparse

    step1 = next((p for p in run.app_map["pages"] if p["route"] == "/checkout-step-one.html"), {})
    seen = [(f.get("empty_submit") or {}).get("error", "") for f in step1.get("forms", [])]
    if not any("First name is required" in e for e in seen):
        problems.append(f"discovery did not record the message an empty checkout form shows: {seen}")
    empty = [r for r in run.rows if r["title"].startswith("Empty submission") and "checkout-step-one" in r["title"]]
    if not empty or empty[0]["bucket"] != "passed":
        problems.append(f"the empty-submission test should pass: {[(r['title'], r['bucket']) for r in empty]}")
    blank = [r for r in run.rows if r["title"].startswith("Spaces-only values") and "checkout-step-one" in r["title"]]
    if not blank or blank[0]["bucket"] != "needs_review":  # the site accepts spaces; inferred rule, so a person decides
        problems.append(f"the spaces-only test should end as needs review: {[(r['title'], r['bucket']) for r in blank]}")

    # A test for an app page that ends on the login screen ran signed out (RUN-2026-000031).
    problems += [f"{r['test_id']} ran signed out (ended on {urlparse(r['url']).path}): {r['title']}" for r in run.rows
                 if r.get("target_url") in APP_ROUTES and r.get("url") and urlparse(r["url"]).path == "/"
                 and not r["title"].startswith("Protected page")]  # access checks run signed out on purpose
    return problems
