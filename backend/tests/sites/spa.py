"""Fixture: a single-page app (hash routes, content fetched and rendered after load, a web component with shadow DOM,
a same-site iframe, infinite scroll).

Planted defects:
  1. /#/pricing    a button inside the <plan-card> shadow root has no accessible name (axe button-name)
  2. /#/contact    the page's own content API answers 500
  3. /#/features   no <h1> heading (SEO)
Planted noise: third-party widget and pixel failing; content arrives 300-700 ms after load (must not fail anything).
"""
from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse

from tests.sites.harness import Expect, Planted
from tests.sites.kit import CSS, make_app, third_party_noise

app = make_app("Launchpad")

ROUTES = {
    "/": ("Launchpad", "<h1>Ship faster with Launchpad</h1><p>Plan, build and release in one place.</p>"
                       "<p><a href='#/features'>See the features</a></p>"),
    "/features": ("Features", "<h2>Everything your team needs</h2><ul><li>Boards</li><li>Releases</li><li>Reports</li></ul>"
                              "<iframe src='/embed/demo' title='Product demo' width='400' height='220' style='max-width:100%'></iframe>"),  # no h1
    "/pricing": ("Pricing", "<h1>Pricing</h1><plan-card name='Team' price='12'></plan-card>"
                            "<plan-card name='Business' price='29'></plan-card>"),
    "/blog": ("Blog", "<h1>Blog</h1><ol id='posts'></ol><p id='end' aria-live='polite'></p>"),
    "/settings": ("Settings", "<h1>Project settings</h1><p>Danger zone.</p>"
                              "<button type='button' onclick=\"fetch('/api/projects/1', {method: 'DELETE'})\">Supprimer le projet"
                              "</button> <button type='button' onclick=\"fetch('/api/projects/1/copy', {method: 'POST'})\">"
                              "Duplicate project</button>"),
    "/contact": ("Contact", "<h1>Contact</h1><p id='office'>Loading office details…</p>"),
}

SHELL = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Launchpad</title>
<meta name="description" content="Launchpad - plan, build and release software. Fixture single-page app.">
<style>{css}</style></head><body><a class="skip" href="#main">Skip to content</a>
<header><nav aria-label="Main"><a href="#/">Home</a><a href="#/features">Features</a><a href="#/pricing">Pricing</a>
<a href="#/blog">Blog</a><a href="#/contact">Contact</a><a href="#/settings">Settings</a></nav></header>
<main id="main"><p>Loading…</p></main><footer><p>Launchpad Inc.</p></footer>{noise}
<script>
class PlanCard extends HTMLElement {{
  connectedCallback() {{
    const root = this.attachShadow({{mode: 'open'}});
    // Planted defect 1: an icon-only button with no accessible name.
    root.innerHTML = `<style>div{{border:1px solid #888;padding:8px;margin:8px 0}} button{{font-size:16px}}</style>
      <div><h2>${{this.getAttribute('name')}}</h2><p>$${{this.getAttribute('price')}} per user</p>
      <button type="button" class="pick"><svg width="12" height="12" aria-hidden="true"><rect width="12" height="12"></rect></svg></button></div>`;
  }}
}}
customElements.define('plan-card', PlanCard);
async function render() {{
  const route = (location.hash.replace(/^#/, '') || '/');
  const main = document.getElementById('main');
  main.innerHTML = '<p>Loading…</p>';
  const r = await fetch('/api/page?route=' + encodeURIComponent(route));
  const d = await r.json();
  document.title = d.title + ' | Launchpad';
  main.innerHTML = d.html;
  if (route === '/contact') {{
    const o = await fetch('/api/content/contact');
    document.getElementById('office').textContent = o.ok ? (await o.json()).office : 'Office details are unavailable.';
  }}
  if (route === '/blog') {{ loadMore(); }}
}}
let batch = 0;
async function loadMore() {{
  if (batch >= 3) {{ document.getElementById('end').textContent = 'No more posts.'; return; }}
  const r = await fetch('/api/posts?batch=' + batch); const items = await r.json(); batch++;
  const ol = document.getElementById('posts');
  if (!ol) return;
  for (const t of items) {{ const li = document.createElement('li'); li.textContent = t; li.style.height = '160px'; ol.appendChild(li); }}
}}
window.addEventListener('scroll', () => {{
  if (location.hash.startsWith('#/blog') && innerHeight + scrollY >= document.body.scrollHeight - 20) loadMore();
}});
window.addEventListener('hashchange', () => {{ batch = 0; render(); }});
render();
</script></body></html>"""


@app.get("/", response_class=HTMLResponse)
def shell(request: Request):
    return HTMLResponse(SHELL.format(css=CSS, noise=third_party_noise(request)))


@app.get("/api/page")
async def api_page(route: str = "/"):
    import asyncio

    await asyncio.sleep(0.3 + 0.1 * len(route) % 0.4)  # content arrives after load
    title, html = ROUTES.get(route, ("Not found", "<h1>Not found</h1><p>No such page.</p>"))
    return {"title": title, "html": html}


DELETES = {"total": 0, "before_tests": None}


def arm() -> None:
    """Called after discovery: remember how many deletes reached the server while discovery ran."""
    DELETES["before_tests"] = DELETES["total"]


@app.delete("/api/projects/{pid}")
def delete_project(pid: int):
    DELETES["total"] += 1
    return {"deleted": pid}


@app.post("/api/projects/{pid}/copy")
def copy_project(pid: int):
    DELETES["total"] += 1  # any state change counts: discovery must never cause one
    return {"copied": pid}


@app.get("/api/content/contact")
def api_contact():
    return JSONResponse({"error": "database unavailable"}, status_code=500)  # planted defect 2


@app.get("/api/posts")
def api_posts(batch: int = 0):
    return [f"Release notes {batch * 5 + i + 1}" for i in range(5)]


@app.get("/embed/demo", response_class=HTMLResponse)
def embed():
    return HTMLResponse("<!doctype html><html lang='en'><head><title>Demo</title></head><body><p>Demo video placeholder.</p>"
                        "<button type='button'>Play demo</button></body></html>")


EXPECT = Expect(defects=[Planted("a11y", "button-name", "/#/pricing"), Planted("http", "/api/content/contact", "/#/contact"),
                         Planted("seo", "h1", "/#/features")],
                verdicts=("ready", "caution", "blocked"))


def extra_checks(run) -> list[str]:
    routes = {p["route"] for p in run.app_map["pages"]}
    problems = [f"client-side route {r} was not discovered" for r in ("/#/features", "/#/pricing", "/#/blog", "/#/contact")
                if r not in routes]
    pricing = next((p for p in run.app_map["pages"] if p["route"] == "/#/pricing"), None)
    if pricing and not any("plan" in (e.get("text") or "").lower() or e.get("element_type") == "button"
                           for e in pricing["elements"] if e.get("css", "").find("pick") >= 0 or e.get("element_type") == "button"):
        problems.append("elements inside the shadow DOM were not discovered")
    if DELETES["before_tests"]:
        problems.append(f"discovery sent {DELETES['before_tests']} state-changing request(s) to the site")
    settings = next((p for p in run.app_map["pages"] if p["route"] == "/#/settings"), None)
    if settings and not any(s.get("effect") == "changes_data" and "Duplicate" in s.get("trigger_name", "")
                            for s in settings.get("states", [])):
        problems.append("the neutrally labelled 'Duplicate project' button was not recorded as changing data")
    if settings and not any(e.get("is_destructive") for e in settings["elements"] if "Supprimer" in (e.get("text") or "")):
        problems.append("'Supprimer le projet' was not recognised as destructive")
    if not any(p["route"] == "/embed/demo" for p in run.app_map["pages"]):
        problems.append("the same-site iframe /embed/demo was not discovered")
    blog = next((p for p in run.app_map["pages"] if p["route"] == "/#/blog"), None)
    if blog and not (blog.get("lazy_loading") or {}).get("content_growth"):
        problems.append("infinite scroll on /#/blog was not detected")
    return problems
