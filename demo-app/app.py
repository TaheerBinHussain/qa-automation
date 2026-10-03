"""DemoShop — a small, intentionally imperfect web shop used to demonstrate the QA platform end-to-end.

Known, deliberate defects (so the platform has something real to find):
  1. POST /api/register always returns HTTP 500 -> registration confirmation never shows.
  2. Search for a term containing a quote character returns HTTP 500.
  3. The Contact page throws an uncaught JavaScript TypeError on load.
  4. The About page references a missing image (HTTP 404).
  5. Cart quantity input accepts 0 although the label says "1-10" (server clamps silently).
Demo login: demo@example.com / demo1234
"""
from __future__ import annotations

import html
import secrets

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

app = FastAPI(title="DemoShop", docs_url=None, redoc_url=None)

USERS = {"demo@example.com": {"password": "demo1234", "name": "Demo User"}}
SESSIONS: dict[str, str] = {}
CARTS: dict[str, dict[int, int]] = {}
PRODUCTS = [
    {"id": 1, "name": "Trail Running Shoes", "price": 89.0, "desc": "Lightweight shoes for off-road running."},
    {"id": 2, "name": "Waterproof Jacket", "price": 129.0, "desc": "Breathable 3-layer shell jacket."},
    {"id": 3, "name": "Insulated Bottle", "price": 24.5, "desc": "Keeps drinks cold for 24 hours."},
    {"id": 4, "name": "Hiking Backpack", "price": 74.0, "desc": "28L daypack with rain cover."},
]


def current_user(request: Request) -> str | None:
    return SESSIONS.get(request.cookies.get("demo_session", ""))


def page(title: str, body: str, request: Request, extra_head: str = "") -> HTMLResponse:
    user = current_user(request)
    auth_links = (
        f'<a href="/dashboard">Dashboard</a> <a href="/cart" data-testid="nav-cart">Cart</a> '
        f'<a href="/logout" data-testid="nav-logout">Log out</a>'
        if user else '<a href="/login" data-testid="nav-login">Log in</a> <a href="/register" data-testid="nav-register">Sign up</a>'
    )
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title} | DemoShop</title>
<style>body{{font-family:system-ui,sans-serif;max-width:900px;margin:0 auto;padding:16px}}nav a{{margin-right:12px}}
.error{{color:#b00020}}.ok{{color:#0a7d32}}label{{display:block;margin-top:10px}}input,textarea,select{{padding:6px;min-width:260px}}
.card{{border:1px solid #ddd;padding:12px;margin:8px 0;border-radius:8px}}@media (max-width:600px){{nav{{display:flex;flex-direction:column}}}}</style>
{extra_head}</head><body>
<nav aria-label="Main"><a href="/" data-testid="nav-home">Home</a><a href="/products" data-testid="nav-products">Products</a>
<a href="/search">Search</a><a href="/contact">Contact</a><a href="/about">About</a>{auth_links}</nav>
<main>{body}</main><footer><p>&copy; DemoShop</p></footer></body></html>""")


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    return "User-agent: *\nDisallow: /admin\n"


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return page("Home", """<h1>Welcome to DemoShop</h1><p>Outdoor gear for every trail.</p>
<a href="/products" class="cta">Browse products</a>""", request)


@app.get("/about", response_class=HTMLResponse)
def about(request: Request):
    return page("About", '<h1>About us</h1><img src="/static/team.png" alt="Our team"><p>Founded in 2020.</p>', request)


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, error: str = ""):
    err = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""
    return page("Log in", f"""<h1>Log in</h1>{err}
<form method="post" action="/login" id="login-form">
<label for="email">Email</label><input id="email" name="email" type="email" required autocomplete="username">
<label for="password">Password</label><input id="password" name="password" type="password" required minlength="6" autocomplete="current-password">
<button type="submit" data-testid="login-submit">Log in</button></form>
<p>No account? <a href="/register">Create an account</a></p>""", request)


@app.post("/login")
def login(email: str = Form(""), password: str = Form("")):
    user = USERS.get(email.strip().lower())
    if not user or user["password"] != password:
        return RedirectResponse("/login?error=Invalid+email+or+password", status_code=303)
    token = secrets.token_hex(16)
    SESSIONS[token] = email.strip().lower()
    resp = RedirectResponse("/dashboard", status_code=303)
    resp.set_cookie("demo_session", token, httponly=True, samesite="lax")
    return resp


@app.get("/logout")
def logout(request: Request):
    SESSIONS.pop(request.cookies.get("demo_session", ""), None)
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie("demo_session")
    return resp


@app.get("/register", response_class=HTMLResponse)
def register_form(request: Request):
    return page("Create account", """<h1>Create an account</h1>
<form id="register-form" novalidate>
<label for="name">Full name</label><input id="name" name="name" required maxlength="50">
<label for="reg-email">Email</label><input id="reg-email" name="email" type="email" required>
<label for="reg-password">Password</label><input id="reg-password" name="password" type="password" required minlength="8">
<label for="reg-confirm">Confirm password</label><input id="reg-confirm" name="confirm" type="password" required minlength="8">
<button type="submit" data-testid="register-submit">Sign up</button></form>
<p id="register-message" role="status"></p>
<script>
document.getElementById('register-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const f = e.target, msg = document.getElementById('register-message');
  msg.className = 'error';
  if (!f.name.value.trim() || !f.email.value.trim() || !f.password.value) { msg.textContent = 'All fields are required.'; return; }
  if (!/^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$/.test(f.email.value)) { msg.textContent = 'Please enter a valid email address.'; return; }
  if (f.password.value.length < 8) { msg.textContent = 'Password must be at least 8 characters.'; return; }
  if (f.password.value !== f.confirm.value) { msg.textContent = 'Passwords do not match.'; return; }
  const r = await fetch('/api/register', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({name: f.name.value, email: f.email.value, password: f.password.value})});
  if (r.ok) { msg.className = 'ok'; msg.textContent = 'Account created! Please check your email.'; }
  else { msg.textContent = 'Something went wrong. Please try again later.'; }
});
</script>""", request)


@app.post("/api/register")
async def api_register(request: Request):
    # DEFECT 1: unhandled server error on every registration.
    return JSONResponse({"detail": "Internal Server Error"}, status_code=500)


@app.get("/products", response_class=HTMLResponse)
def products(request: Request):
    cards = "".join(
        f'<div class="card" data-testid="product-{p["id"]}"><h2>{p["name"]}</h2><p>${p["price"]:.2f}</p>'
        f'<a href="/products/{p["id"]}">View details</a></div>' for p in PRODUCTS)
    return page("Products", f"<h1>Products</h1>{cards}", request)


@app.get("/products/{pid}", response_class=HTMLResponse)
def product_detail(pid: int, request: Request):
    p = next((x for x in PRODUCTS if x["id"] == pid), None)
    if not p:
        return HTMLResponse(page("Not found", "<h1>Product not found</h1>", request).body, status_code=404)
    return page(p["name"], f"""<h1>{p['name']}</h1><p>{p['desc']}</p><p class="price">${p['price']:.2f}</p>
<label for="qty">Quantity (1-10)</label><input id="qty" type="number" value="1" max="10">
<button id="add-to-cart" data-testid="add-to-cart">Add to cart</button><p id="cart-status" role="status"></p>
<script>
document.getElementById('add-to-cart').addEventListener('click', async () => {{
  const r = await fetch('/api/cart', {{method: 'POST', headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify({{product_id: {p['id']}, qty: parseInt(document.getElementById('qty').value || '0')}})}});
  const s = document.getElementById('cart-status');
  if (r.status === 401) {{ s.className='error'; s.textContent = 'Please log in to add items to your cart.'; return; }}
  s.className = r.ok ? 'ok' : 'error'; s.textContent = r.ok ? 'Added to cart' : 'Could not add to cart';
}});
</script>""", request)


@app.post("/api/cart")
async def add_to_cart(request: Request):
    user = current_user(request)
    if not user:
        return JSONResponse({"detail": "login required"}, status_code=401)
    data = await request.json()
    qty = max(0, min(int(data.get("qty", 1)), 10))  # DEFECT 5: accepts 0 silently
    cart = CARTS.setdefault(user, {})
    cart[int(data["product_id"])] = cart.get(int(data["product_id"]), 0) + qty
    return {"ok": True, "items": sum(cart.values())}


@app.get("/cart", response_class=HTMLResponse)
def cart(request: Request):
    user = current_user(request)
    if not user:
        return RedirectResponse("/login?error=Please+log+in", status_code=303)
    items = CARTS.get(user, {})
    rows = "".join(f"<li>{next(p['name'] for p in PRODUCTS if p['id'] == pid)} x {q}</li>" for pid, q in items.items())
    total = sum(next(p['price'] for p in PRODUCTS if p['id'] == pid) * q for pid, q in items.items())
    return page("Cart", f"""<h1>Your cart</h1><ul id="cart-items">{rows or '<li>Your cart is empty</li>'}</ul>
<p>Total: <strong id="cart-total">${total:.2f}</strong></p><a href="/checkout">Proceed to checkout</a>""", request)


@app.get("/checkout", response_class=HTMLResponse)
def checkout(request: Request):
    if not current_user(request):
        return RedirectResponse("/login?error=Please+log+in", status_code=303)
    return page("Checkout", """<h1>Checkout</h1><form method="post" action="/checkout" id="checkout-form">
<label for="fullname">Full name</label><input id="fullname" name="fullname" required>
<label for="address">Shipping address</label><textarea id="address" name="address" required maxlength="200"></textarea>
<label for="card">Card number</label><input id="card" name="card" required pattern="[0-9]{16}" inputmode="numeric">
<button type="submit">Place order</button></form>""", request)


@app.post("/checkout", response_class=HTMLResponse)
def place_order(request: Request, fullname: str = Form(""), address: str = Form(""), card: str = Form("")):
    if not current_user(request):
        return RedirectResponse("/login", status_code=303)
    CARTS.pop(current_user(request), None)
    return page("Order placed", "<h1>Thank you!</h1><p class='ok'>Your order has been placed.</p>", request)


@app.get("/search", response_class=HTMLResponse)
def search(request: Request, q: str = ""):
    if "'" in q or '"' in q:
        # DEFECT 2: unescaped quote breaks the "query".
        return HTMLResponse("<h1>500 Internal Server Error</h1>", status_code=500)
    results = [p for p in PRODUCTS if q and q.lower() in p["name"].lower()]
    body = "".join(f'<li><a href="/products/{p["id"]}">{p["name"]}</a></li>' for p in results)
    msg = "" if not q else (f"<p id='result-count'>{len(results)} result(s) for &quot;{html.escape(q)}&quot;</p>"
                            if results else f"<p id='result-count'>No results for &quot;{html.escape(q)}&quot;</p>")
    return page("Search", f"""<h1>Search products</h1><form method="get" action="/search" role="search">
<label for="q">Search</label><input id="q" name="q" type="search" value="{html.escape(q)}" maxlength="100" placeholder="Search products">
<button type="submit">Search</button></form>{msg}<ul id="results">{body}</ul>""", request)


@app.get("/contact", response_class=HTMLResponse)
def contact(request: Request):
    return page("Contact", """<h1>Contact us</h1><form method="post" action="/contact" id="contact-form">
<label for="c-email">Your email</label><input id="c-email" name="email" type="email" required>
<label for="topic">Topic</label><select id="topic" name="topic"><option value="general">General</option>
<option value="order">Order</option><option value="returns">Returns</option></select>
<label for="message">Message</label><textarea id="message" name="message" required maxlength="500"></textarea>
<label><input type="checkbox" name="subscribe" id="subscribe"> Subscribe to newsletter</label>
<button type="submit">Send message</button></form>
<script>/* DEFECT 3 */ document.getElementById('chat-widget').addEventListener('click', () => {});</script>""", request)


@app.post("/contact", response_class=HTMLResponse)
def contact_submit(request: Request, email: str = Form(""), message: str = Form("")):
    if not email or not message:
        return page("Contact", "<h1>Contact us</h1><p class='error' role='alert'>Email and message are required.</p>", request)
    return page("Contact", "<h1>Thanks!</h1><p class='ok' role='status'>Your message has been sent.</p>", request)


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    user = current_user(request)
    if not user:
        return RedirectResponse("/login?error=Please+log+in", status_code=303)
    return page("Dashboard", f"""<h1>Dashboard</h1><p data-testid="welcome">Welcome back, {html.escape(USERS[user]['name'])}!</p>
<ul><li><a href="/cart">View cart</a></li><li><a href="/profile">Profile settings</a></li></ul>""", request)


@app.get("/profile", response_class=HTMLResponse)
def profile(request: Request, saved: int = 0):
    user = current_user(request)
    if not user:
        return RedirectResponse("/login?error=Please+log+in", status_code=303)
    ok = "<p class='ok' role='status'>Profile updated</p>" if saved else ""
    return page("Profile", f"""<h1>Profile settings</h1>{ok}<form method="post" action="/profile">
<label for="display-name">Display name</label><input id="display-name" name="display_name" value="{html.escape(USERS[user]['name'])}" required maxlength="40">
<button type="submit">Save changes</button></form>
<form method="post" action="/account/delete"><button type="submit" class="danger">Delete account</button></form>""", request)


@app.post("/profile")
def profile_save(request: Request, display_name: str = Form("")):
    user = current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if display_name.strip():
        USERS[user]["name"] = display_name.strip()[:40]
    return RedirectResponse("/profile?saved=1", status_code=303)


@app.get("/health")
def health():
    return {"ok": True}
