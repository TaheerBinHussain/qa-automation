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
NAV = [("/", "Home"), ("/category/news/", "News"), ("/deals/", "Deals"), ("/about/", "About"), ("/calendar/2026/10/01/", "Events"),
       ("/members/", "Members"), ("/tips/", "Tips")]
POSTS = {"hello-garden": "Hello, garden", "second-post": "Pruning roses in autumn", "third-post": "Composting basics"}
THEME = "/wp-content/themes/quiet/theme.js"

app = make_app(SITE)
_lock = threading.Lock()
_state = {"about_loads": 0, "fail_next_deals": False, "tips_down": False}


def arm() -> None:
    """Called after discovery: the next /api/deals request fails once, and /tips/ starts answering with the host's
    "Application error" page (HTTP 503, no lang, an untitled frame), like an overloaded free-tier host."""
    _state["fail_next_deals"] = True
    _state["tips_down"] = True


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
    return P(request, "Latest posts", SEARCH_FORM + items)


ARCHIVE = {f"archive-post-{n}": f"Archive post {n}" for n in range(1, 301)}  # only in the sitemap


@app.get("/sitemap.xml")
def sitemap(request: Request):
    base = f"{request.url.scheme}://{request.url.netloc}"
    urls = [f"{base}/"] + [f"{base}/blog/{slug}/" for slug in list(ARCHIVE) + list(POSTS)]
    body = "".join(f"<url><loc>{u}</loc></url>" for u in urls)
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                    f"{body}</urlset>", media_type="application/xml")


@app.get("/calendar/{y}/{m}/{d}/", response_class=HTMLResponse)
def calendar(request: Request, y: int, m: int, d: int):
    # Crawl trap: every day links to the next one, forever; plus filter/sort and session-id variants.
    nxt = f"/calendar/{y}/{m}/{d + 1:02d}/"
    links = (f'<p><a href="{nxt}">Next day</a></p><p><a href="?sort=date&amp;view=list">List view</a> '
             f'<a href="?sort=title&amp;view=grid">Grid view</a> <a href="?sort=date&amp;view=grid&amp;type=talk">Talks</a> '
             f'<a href="?sort=title&amp;view=list&amp;type=walk">Walks</a> <a href="?sid=abc{d}">Members</a></p>')
    return P(request, f"Events on {y}-{m:02d}-{d:02d}", "<p>No events planned.</p>" + links)


@app.get("/blog/{slug}/", response_class=HTMLResponse)
def post(request: Request, slug: str):
    if slug in ARCHIVE:
        return P(request, ARCHIVE[slug], "<p>An older note from the archive.</p>")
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


SEARCH_FORM = ('<form action="/search/" method="get" role="search"><label for="q">Search the blog</label>'
               '<input id="q" name="q" type="search"><button type="submit">Search</button></form>')


@app.get("/search/", response_class=HTMLResponse)
def search(request: Request, q: str = ""):
    # Planted defect 4: the query is written into the page as HTML by a script (DOM-based cross-site scripting).
    script = ("<script>document.addEventListener('DOMContentLoaded', () => { const q = new URLSearchParams(location.search)"
              ".get('q') || ''; document.getElementById('res').innerHTML = 'Results for ' + q; });</script>")
    return P(request, "Search", SEARCH_FORM + '<p id="res"></p>', extra_head=script)


@app.get("/members/")
def members():
    # Members-only area behind HTTP authentication: a link to it is not a broken link.
    return Response("Members only", status_code=401, headers={"WWW-Authenticate": 'Basic realm="members"'})


@app.get("/category/news/", response_class=HTMLResponse)
def news(request: Request):
    # Planted defect 3: an RSS icon link with no text or label.
    return P(request, "News", '<p>Garden club news.</p><p><a href="/feed/"><svg width="16" height="16" aria-hidden="true">'
             '<circle cx="8" cy="8" r="6"></circle></svg></a></p>'
             '<p><a href="/blog/hello-garden/">Hello, garden</a></p>')


@app.get("/feed/")
def feed():
    return Response("<rss version='2.0'><channel><title>News</title></channel></rss>", media_type="application/rss+xml")


@app.get("/tips/", response_class=HTMLResponse)
def tips(request: Request):
    if _state["tips_down"]:
        return HTMLResponse("<html><head><title>Application Error</title></head><body><iframe src='about:blank' "
                            "style='width:100%;height:90vh;border:0'></iframe></body></html>", status_code=503)
    return P(request, "Garden tips", "<p>Water in the morning, mulch in the autumn.</p>")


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
                         Planted("a11y", "link-name", "/category/news/"), Planted("text", "script"),
                         # /tips/ is down (503) for the whole run: a real dead page and a real broken link.
                         Planted("http", "/tips/ answers HTTP 503"), Planted("link", "tips")],
                verdicts=("ready", "caution", "blocked"))


def extra_checks(run) -> list[str]:
    problems = []
    # /tips/ answers the host's 503 error page during the run: the page being down is reported, but nothing on the
    # error page itself is audited (no lang, untitled frame) and no test on it is blamed on the test.
    problems += [f"{r['test_id']} on the host's error page became a test issue: {r['title']}" for r in run.rows
                 if (r.get("url") or "").rstrip("/").endswith("/tips") and r["bucket"] == "test_issue"]
    problems += [f"the host's error page was audited: {f['key']}" for f in run.insights["key_findings"]
                 if any(p.rstrip("/").endswith("/tips") for p in f["pages"]) and not f["key"].startswith(("http|", "links|"))]
    crawl = run.app_map.get("crawl", {})
    if crawl.get("pages_found", 0) < 300:
        problems.append(f"the 300 sitemap posts should count as found, pages_found={crawl.get('pages_found')}")
    posts = next((t for t in crawl.get("templates", []) if t["template"] == "/blog/*"), None)
    if not posts or posts["sampled"] > 3:
        problems.append(f"blog posts should be sampled (at most 3 of {posts and posts['found']}), got {posts}")
    routes = [p["route"] for p in run.app_map["pages"]]
    if sum(r.startswith("/calendar/") for r in routes) > 6:
        problems.append(f"the endless calendar was crawled too far: {[r for r in routes if r.startswith('/calendar/')]}")
    if any("sid=" in r for r in routes):
        problems.append("a session-id URL was crawled as a separate page")
    if not any(p["url"].rstrip("/").endswith("/members") for p in run.app_map.get("protected_pages", [])):
        problems.append("the members-only (HTTP authentication) page was not recorded as needing a login")
    if "/blog/second-post/" not in routes:
        problems.append("a post the site links to was not sampled (sitemap URLs must not crowd out linked pages)")
    script = [f for f in run.insights["key_findings"] if f["key"].startswith("script|")]
    if len(script) != 1:
        problems.append(f"the site-wide theme error should be one cause, got {len(script)}")
    elif len(script[0]["pages"]) < 4:
        problems.append(f"the site-wide theme error should list every page it appears on, got {script[0]['pages']}")
    for r in run.rows:
        if r["bucket"] == "application_defect" and ("deals" in (r.get("url") or "") and "classList" not in r["error_message"]
                                                    and "/tips/" not in r["error_message"]):
            problems.append(f"{r['test_id']} confirmed an intermittent API failure as a defect")
        if r["bucket"] == "application_defect" and "Banner rotation" in r["error_message"]:
            problems.append(f"{r['test_id']} failed on a flaky error")
    return problems
