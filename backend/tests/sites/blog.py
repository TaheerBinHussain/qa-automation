"""Fixture: a blog on a CMS (WordPress-like URLs, theme files under /wp-content/, comments, categories).

Planted defects:
  1. every page   the theme script throws (TypeError ... classList): one site-wide cause listing all its pages
  2. /blog/second-post/   a first-party image that 404s
  3. /category/news/      an icon link with no readable name (axe link-name)
Planted noise / traps:
  - /about/       an inline script that throws on every other load (flaky): must never fail a test
  - /deals/       its API answers 500 exactly once, after discovery (intermittent): re-run confirms it is not a defect
  - third-party widget and pixel failing on every page
"""
import threading

from fastapi import Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from tests.sites.harness import Expect, Planted
from tests.sites.kit import make_app, page

SITE = "Quiet Garden Blog"
NAV = [("/", "Home"), ("/category/news/", "News"), ("/deals/", "Deals"), ("/about/", "About")]
POSTS = {"hello-garden": "Hello, garden", "second-post": "Pruning roses in autumn", "third-post": "Composting basics"}
THEME = "/wp-content/themes/quiet/theme.js"

app = make_app(SITE)
_lock = threading.Lock()
_state = {"about_loads": 0, "fail_next_deals": False}


def arm() -> None:
    """Called after discovery: the next /api/deals request fails once."""
    _state["fail_next_deals"] = True


def P(request, title, body, **kw):
    head = f'<script src="{THEME}" defer></script>' + kw.pop("extra_head", "")
    return page(request, title, body, nav=NAV, site=SITE, extra_head=head,
                footer='<p>Powered by a CMS. <a href="/about/">About this blog</a></p>', **kw)


@app.get(THEME)
def theme():
    # Planted defect 1: the theme looks for an element that no page has.
    return Response("document.querySelector('.site-branding').classList.add('ready');", media_type="application/javascript")


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    items = "".join(f'<article><h2><a href="/blog/{slug}/">{title}</a></h2><p>A short note about {title.lower()}.</p></article>'
                    for slug, title in POSTS.items())
    return P(request, "Latest posts", items)


@app.get("/blog/{slug}/", response_class=HTMLResponse)
def post(request: Request, slug: str):
    if slug not in POSTS:
        return P(request, "Page not found", "<p>Nothing here.</p>", status=404)
    img = ('<img src="/wp-content/uploads/2026/09/missing-roses.jpg" alt="Roses after pruning" width="400" height="260">'
           if slug == "second-post" else  # planted defect 2
           f'<img src="/wp-content/uploads/2026/09/{slug}.png" alt="Garden photo" width="400" height="260">')
    comments = ('<h2>Leave a comment</h2><form action="/comments" method="post"><input type="hidden" name="post" value="'
                f'{slug}"><label for="c-name">Name</label><input id="c-name" name="name" required>'
                '<label for="c-text">Comment</label><textarea id="c-text" name="comment" required></textarea>'
                '<button type="submit">Post comment</button></form>')
    return P(request, POSTS[slug], f"{img}<p>Notes from the garden.</p>{comments}")


@app.get("/wp-content/uploads/2026/09/{name}")
def upload(name: str):
    if name.startswith("missing"):
        return Response(status_code=404)
    return Response(bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                                  "1f15c4890000000d49444154789c6360000002000154a24f5f0000000049454e44ae426082"),
                    media_type="image/png")


@app.post("/comments", response_class=HTMLResponse)
def comment(request: Request, post: str = Form(""), name: str = Form(""), comment: str = Form("")):
    return P(request, "Comment received", "<p>Your comment is awaiting moderation.</p>")


@app.get("/category/news/", response_class=HTMLResponse)
def news(request: Request):
    # Planted defect 3: an RSS icon link with no text or label.
    return P(request, "News", '<p>Garden club news.</p><p><a href="/feed/"><svg width="16" height="16" aria-hidden="true">'
             '<circle cx="8" cy="8" r="6"></circle></svg></a></p>'
             '<p><a href="/blog/hello-garden/">Hello, garden</a></p>')


@app.get("/feed/")
def feed():
    return Response("<rss version='2.0'><channel><title>News</title></channel></rss>", media_type="application/rss+xml")


@app.get("/about/", response_class=HTMLResponse)
def about(request: Request):
    with _lock:
        _state["about_loads"] += 1
        flaky = _state["about_loads"] % 2 == 0
    extra = "<script>throw new Error('Banner rotation failed to start');</script>" if flaky else ""
    return P(request, "About", "<p>A small blog about a quiet garden.</p>", extra_head=extra)


@app.get("/deals/", response_class=HTMLResponse)
def deals(request: Request):
    script = ("<script>fetch('/api/deals').then(r => r.json()).then(d => {document.getElementById('deals').textContent ="
              " d.items.join(', ');}).catch(() => {});</script>")
    return P(request, "Seed deals", '<p id="deals">Loading deals…</p>', extra_head=script)


@app.get("/api/deals")
def api_deals():
    with _lock:
        fail = _state["fail_next_deals"]
        _state["fail_next_deals"] = False
    if fail:
        return JSONResponse({"error": "temporarily unavailable"}, status_code=500)
    return {"items": ["Tomato seeds 20% off", "Free compost bag"]}


EXPECT = Expect(defects=[Planted("script", "classList"), Planted("image", "missing-roses", "/blog/second-post/"),
                         Planted("a11y", "link-name", "/category/news/")],
                verdicts=("ready", "caution", "blocked"))


def extra_checks(run) -> list[str]:
    problems = []
    script = [f for f in run.insights["key_findings"] if f["key"].startswith("script|")]
    if len(script) != 1:
        problems.append(f"the site-wide theme error should be one cause, got {len(script)}")
    elif len(script[0]["pages"]) < 4:
        problems.append(f"the site-wide theme error should list every page it appears on, got {script[0]['pages']}")
    for r in run.rows:
        if r["bucket"] == "application_defect" and ("deals" in (r.get("url") or "") and "classList" not in r["error_message"]):
            problems.append(f"{r['test_id']} confirmed an intermittent API failure as a defect")
        if r["bucket"] == "application_defect" and "Banner rotation" in r["error_message"]:
            problems.append(f"{r['test_id']} failed on a flaky error")
    return problems
