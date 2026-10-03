"""Fixture: a small online store that is not Shopify (WooCommerce-like URLs, its own cart).

Planted defects:
  1. /about        image without alt text (axe image-alt)
  2. /shop         link to a product page that returns 404
  3. /contact      no <h1> heading (SEO)
  4. /cart         the site's own inline script throws on load
Planted noise: a third-party widget that throws and a third-party pixel that fails (every page).
"""
from fastapi import Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from tests.sites.harness import Expect, Planted
from tests.sites.kit import make_app, newsletter, page

SITE = "Mug Shop"
NAV = [("/", "Home"), ("/shop", "Shop"), ("/cart", "Cart"), ("/about", "About us"), ("/contact", "Contact")]
PRODUCTS = {"blue-mug": ("Blue mug", 12), "red-mug": ("Red mug", 14), "green-mug": ("Green mug", 13)}

app = make_app(SITE)


def P(request, title, body, **kw):
    return page(request, title, body, nav=NAV, site=SITE, footer=newsletter(), **kw)


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return P(request, "Handmade mugs", '<p>Ceramic mugs made by hand. Free delivery over $30.</p>'
             '<p><a href="/shop">Browse all mugs</a></p>')


@app.get("/shop", response_class=HTMLResponse)
def shop(request: Request):
    cards = "".join(f'<div class="card"><h2><a href="/product/{slug}">{name}</a></h2><p>${price}</p></div>'
                    for slug, (name, price) in PRODUCTS.items())
    cards += '<div class="card"><h2><a href="/product/yellow-mug">Yellow mug</a></h2><p>$15</p></div>'  # planted 404
    return P(request, "Shop", f'<div class="grid">{cards}</div>')


@app.get("/product/{slug}", response_class=HTMLResponse)
def product(request: Request, slug: str):
    if slug not in PRODUCTS:
        return P(request, "Not found", "<p>This product does not exist.</p>", status=404)
    name, price = PRODUCTS[slug]
    return P(request, name, f'<img src="/static/{slug}.png" alt="{name} on a wooden table" width="300" height="200">'
             f'<p class="price">${price}</p><form action="/cart/add" method="post"><input type="hidden" name="slug" value="{slug}">'
             f'<label for="qty">Quantity</label><input id="qty" name="qty" type="number" min="1" max="10" value="1">'
             f'<button type="submit">Add to cart</button></form>')


@app.get("/static/{name}")
def static(name: str):
    from fastapi.responses import Response
    # 1x1 transparent png
    return Response(bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                                  "1f15c4890000000d49444154789c6360000002000154a24f5f0000000049454e44ae426082"),
                    media_type="image/png")


@app.post("/cart/add")
def cart_add(slug: str = Form(""), qty: int = Form(1)):
    return RedirectResponse("/cart", status_code=303)


@app.get("/cart", response_class=HTMLResponse)
def cart(request: Request):
    broken = "<script>document.addEventListener('DOMContentLoaded', function(){ updateCartTotals(); });</script>"
    return P(request, "Your cart", '<p>Your cart is empty.</p><p><a href="/shop">Continue shopping</a></p>',
             extra_head=broken)  # planted: updateCartTotals is not defined


@app.get("/about", response_class=HTMLResponse)
def about(request: Request):
    return P(request, "About us", '<p>We are a two-person pottery studio.</p>'
             '<img src="/static/studio.png" width="300" height="200">')  # planted: no alt


@app.get("/contact", response_class=HTMLResponse)
def contact(request: Request):
    form = ('<form action="/contact" method="post"><label for="name">Your name</label><input id="name" name="name" required>'
            '<label for="email">Email</label><input id="email" name="email" type="email" required>'
            '<label for="msg">Message</label><textarea id="msg" name="message" required></textarea>'
            '<button type="submit">Send message</button></form>')
    return P(request, "Contact", "<h2>Write to us</h2>" + form, h1="")  # planted: no <h1>


@app.post("/contact", response_class=HTMLResponse)
def contact_post(request: Request, name: str = Form(""), email: str = Form(""), message: str = Form("")):
    return P(request, "Thank you", "<p>Thanks, we will reply within two days.</p>")


@app.post("/newsletter", response_class=HTMLResponse)
def newsletter_post(request: Request, email: str = Form("")):
    return P(request, "Subscribed", "<p>You are subscribed.</p>")


EXPECT = Expect(defects=[Planted("a11y", "image-alt", "/about"), Planted("link", "yellow-mug", "/shop"),
                         Planted("seo", "h1", "/contact"), Planted("script", "updateCartTotals", "/cart")],
                verdicts=("ready", "caution"))
