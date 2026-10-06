"""Building blocks for fixture sites: an accessible page layout, security headers, and planted third-party noise.

Everything here is clean by default (labels, alt text, contrast, landmarks, one <h1>, metadata, security headers), so a
fixture's only defects are the ones it plants on purpose.

Third-party noise: the same server answers on `localhost` as well as `127.0.0.1`. Tests run against 127.0.0.1, so
anything loaded from http://localhost:<port> is another registrable domain - a third party - exactly like an ad pixel.
"""
from __future__ import annotations

import html

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

CSS = """
body{font-family:Arial,sans-serif;margin:0;color:#1a1a1a;background:#fff;line-height:1.5}
nav{display:flex;flex-wrap:wrap;gap:4px 0} form{max-width:100%} input{max-width:100%}
header,footer{background:#f2f2f2;padding:12px 20px} main{padding:20px;max-width:900px}
nav a{margin-inline-end:14px;color:#0645ad} a{color:#0645ad}
.skip{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.skip:focus{width:auto;height:auto;clip:auto;background:#fff} label{display:block;margin-top:8px} input,textarea,select{font-size:16px}
button{font-size:16px;background:#0645ad;color:#fff;border:0;padding:6px 12px} .grid{display:flex;flex-wrap:wrap;gap:16px}
.card{border:1px solid #ccc;padding:10px;width:200px} img{max-width:100%;height:auto}
"""


def make_app(title: str) -> FastAPI:
    app = FastAPI(title=title)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        resp: Response = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        return resp

    @app.get("/cdn-cgi/challenge-platform/scripts/jsd/main.js")
    def cloudflare_passive():
        # Cloudflare adds this bot-management script to ordinary pages; it is not a challenge (Pilot 3: Toolshop).
        return Response("window.__cf_passive = true;", media_type="application/javascript")

    @app.get("/robots.txt", response_class=PlainTextResponse)
    def robots():
        return "User-agent: *\nAllow: /\n"

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    # Planted third-party noise, served under the other host name (see module doc).
    @app.get("/thirdparty/widget.js")
    def widget():
        return Response("setTimeout(function(){ throw new Error('Widget vendor: config missing'); }, 10);",
                        media_type="application/javascript")

    @app.post("/newsletter", response_class=HTMLResponse)
    async def subscribed(request: Request):
        return HTMLResponse("<!doctype html><html lang='en'><head><title>Subscribed</title><meta name='description' "
                            "content='Subscription confirmed.'></head><body><main><h1>Thanks for subscribing</h1></main>"
                            "</body></html>")

    @app.get("/thirdparty/pixel.gif")
    def pixel():
        return Response(status_code=503)

    return app


def third_party_noise(request: Request) -> str:
    """Script and pixel from another 'domain' that fail: must be recorded as noise, never as a site defect."""
    port = request.url.port
    return (f'<script src="http://localhost:{port}/thirdparty/widget.js" async></script>'
            f'<img src="http://localhost:{port}/thirdparty/pixel.gif" alt="" width="1" height="1">')


def page(request: Request, title: str, body: str, *, nav: list[tuple[str, str]], lang: str = "en", dir: str = "ltr",
         description: str = "", h1: str | None = None, extra_head: str = "", footer: str = "", status: int = 200,
         noise: bool = True, site: str = "Fixture") -> HTMLResponse:
    heading = f"<h1>{html.escape(h1 if h1 is not None else title)}</h1>" if h1 != "" else ""
    links = "".join(f'<a href="{href}">{html.escape(label)}</a>' for href, label in nav)
    doc = f"""<!doctype html><html lang="{lang}" dir="{dir}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} | {html.escape(site)}</title>
<meta name="description" content="{html.escape(description or (title + ' - ' + site + ' fixture page for automated QA tests.'))}">
<link rel="icon" href="/favicon.ico"><style>{CSS}</style>{extra_head}
<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js" async></script></head>
<body><a class="skip" href="#main">Skip to content</a>
<header><nav aria-label="Main">{links}</nav></header>
<main id="main">{heading}{body}</main>
<footer>{footer}</footer>{third_party_noise(request) if noise else ''}</body></html>"""
    return HTMLResponse(doc, status_code=status)


def newsletter(action: str = "/newsletter", label: str = "Email address", button: str = "Subscribe") -> str:
    return (f'<form action="{action}" method="post" aria-label="Newsletter"><label for="nl-email">{html.escape(label)}</label>'
            f'<input id="nl-email" name="email" type="email" required autocomplete="email">'
            f'<button type="submit">{html.escape(button)}</button></form>')
