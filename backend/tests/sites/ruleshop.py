"""A small shop for the rule-based functional checks (client delivery, part 3), served clean or with one deliberate
defect of each kind the checks look for. The defects mirror documented ones on public practice sites (saucedemo
problem_user, the buggy Toolshop) without copying either site."""
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

ITEMS = [("Claw Hammer", 12.50, "hammer.png"), ("Adjustable Wrench", 8.25, "wrench.png"),
         ("Garden Saw", 21.00, "saw.png"), ("Wood Chisel", 5.75, "chisel.png")]
# Every item is "on sale": the crossed-out regular price is higher than the price range's top and in a different order
# than the prices people pay (Zahrun, a Shopify shop: a list sorted by sale price was reported as unsorted).
WAS = [45.00, 30.00, 25.50, 60.00]


def make(buggy: bool) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None)
    b = "true" if buggy else "false"
    nav = f"""<nav><a href="{'/contact' if buggy else '/'}">Home</a> <a href="/contact">Contact</a>
      <a href="/checkout">Shop demo - Login, Add to Cart, Submit order</a>
      <a href="/cart" class="cart-link">Cart <span class="cart-badge" id="badge"></span></a></nav>
      <form action="/search" method="get" role="search"><input name="q" placeholder="Search"><button>Search</button></form>"""
    common = f"""<script>const BUGGY = {b};
      const cart = () => JSON.parse(sessionStorage.cart || '[]');
      const show = () => {{ document.getElementById('badge').textContent = cart().length || ''; }};
      document.addEventListener('DOMContentLoaded', show);</script>"""

    @app.get("/", response_class=HTMLResponse)
    def shop():
        cards = "".join(
            f"""<div class="card" data-price="{p}"><a href="/product/{i}"><img src="/img/{'dog.png' if buggy else img}" alt="{n}"></a>
            <h3><a href="/product/{i}">{n}</a></h3><div class="price"><span class="vh">Regular price</span> <span class="was" style="text-decoration:line-through">${WAS[i]:.2f}</span>
              <span class="vh">Sale price</span>${p:.2f} <span class="save"> Save {round(100 - 100 * p / WAS[i])}% </span></div>
            <button class="add" data-i="{i}">Add to cart</button></div>""" for i, (n, p, img) in enumerate(ITEMS))
        return f"""<html><head><title>Tool shop</title>{common}</head><body>{nav}<h1>Tools</h1>
          <label>Sort <select id="sort"><option value="">Featured</option><option value="az">Name (A to Z)</option>
            <option value="za">Name (Z to A)</option><option value="lohi">Price (low to high)</option>
            <option value="hilo">Price (high to low)</option></select></label>
          <span>Max price</span> <span id="maxprice" role="slider" tabindex="0" aria-label="Max price" aria-valuemin="0"
            aria-valuemax="25" aria-valuenow="25" style="display:inline-block;width:20px;height:20px;background:#888"></span>
          <div id="list">{cards}</div>
          <script>
            const list = document.getElementById('list');
            document.getElementById('sort').onchange = (e) => {{
              const v = e.target.value; if (BUGGY) return;  // the buggy shop ignores the choice
              const cards = Array.from(list.children);
              const key = (c) => v.startsWith('a') || v.startsWith('z') ? c.querySelector('h3').innerText : +c.dataset.price;
              cards.sort((x, y) => key(x) < key(y) ? -1 : key(x) > key(y) ? 1 : 0);
              if (v === 'za' || v === 'hilo') cards.reverse();
              cards.forEach((c) => list.appendChild(c)); }};
            const slider = document.getElementById('maxprice');  // an ARIA slider, like Toolshop's price range
            slider.onkeydown = (e) => {{ if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
              const v = Math.max(0, Math.min(25, +slider.getAttribute('aria-valuenow') + (e.key === 'ArrowLeft' ? -1 : 1)));
              slider.setAttribute('aria-valuenow', v); if (BUGGY) return;
              Array.from(list.children).forEach((c) => c.style.display = +c.dataset.price <= v ? '' : 'none'); }};
            document.querySelectorAll('.add').forEach((btn) => btn.onclick = () => {{
              const i = +btn.dataset.i;
              if (BUGGY && i === 1) return;  // this item cannot be added
              const c = cart(); c.push(i); sessionStorage.cart = JSON.stringify(c); show();
              btn.textContent = 'Remove';
              if (BUGGY && i === 2) document.getElementById('msg').textContent = 'Error: the item could not be added'; }});
          </script><p id="msg" role="alert"></p><a href="/checkout">Checkout</a></body></html>"""

    @app.get("/product/{i}", response_class=HTMLResponse)
    def product(i: int):
        n, p, _ = ITEMS[i]
        return f"<html><head><title>{n}</title>{common}</head><body>{nav}<h1>{n}</h1><p>${p:.2f}</p></body></html>"

    @app.get("/search", response_class=HTMLResponse)
    def search(q: str = ""):
        hits = [] if buggy else [n for n, _, _ in ITEMS if q.lower() in n.lower()]
        body = "".join(f"<p><a href='/'>{n}</a></p>" for n in hits) or "<p>No results found</p>"
        return f"<html><head><title>Search</title>{common}</head><body>{nav}<h1>Search</h1>{body}</body></html>"

    @app.get("/cart", response_class=HTMLResponse)
    def cart():
        return f"""<html><head><title>Cart</title>{common}</head><body>{nav}<section id="cart"><h1>Your cart</h1><div id="rows"></div>
          <p>Subtotal: <span id="sub"></span></p></section><script>
            const ITEMS = {[[n, p] for n, p, _ in ITEMS]};
            const c = cart(); let sum = 0;
            document.getElementById('rows').innerHTML = c.map((i) => {{ sum += ITEMS[i][1];
              return '<div class="row"><h4>' + ITEMS[i][0] + '</h4><span>$' + ITEMS[i][1].toFixed(2) + '</span></div>'; }}).join('');
            document.getElementById('sub').textContent = '$' + (BUGGY ? sum + 1 : sum).toFixed(2);
          </script></body></html>"""

    @app.get("/checkout", response_class=HTMLResponse)
    def checkout():
        return f"""<html><head><title>Checkout</title>{common}</head><body>{nav}<h1>Your details</h1>
          <form id="details" action="/checkout/next" method="get"><input id="first" name="first" placeholder="First Name">
          <input id="last" name="last" placeholder="Last Name"><input id="zip" name="zip" placeholder="Postal Code">
          <button type="submit">Continue</button></form>
          <script>if (BUGGY) document.getElementById('last').addEventListener('input', (e) => {{
            document.getElementById('first').value = e.target.value; e.target.value = ''; }});</script></body></html>"""

    @app.get("/contact", response_class=HTMLResponse)
    def contact():
        # "Forgot password?" opens its form in place: the address stays, and no element is called "recover" (Zahrun).
        return f"""<html><head><title>Contact</title>{common}</head><body>{nav}<h1>Contact us</h1>
          <a href="#recover" id="RecoverPassword">Forgot password?</a>
          <div id="RecoverPasswordForm" style="display:none"><h2>Reset your password</h2>
            <form action="/contact" method="get"><input name="email" placeholder="Email"><button>Submit</button></form></div>
          {'<a href="#nowhere">Opening hours</a>' if buggy else ''}
          <script>document.getElementById('RecoverPassword').onclick = (e) => {{ e.preventDefault();
            document.getElementById('RecoverPasswordForm').style.display = 'block'; }};</script></body></html>"""

    @app.get("/img/{name}")
    def img(name: str):
        from fastapi.responses import Response
        png = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                            "1f15c4890000000d49444154789c6360f8cf00000301010018dd8db40000000049454e44ae426082")
        return Response(png, media_type="image/png")

    return app
