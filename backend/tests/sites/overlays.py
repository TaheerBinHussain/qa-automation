"""Fixture: a brewery's marketing site covered in overlays: a consent-platform cookie banner (OneTrust-like markup), an
age gate, a newsletter popup that appears after a delay, a country selector on the shop page and a chat widget.

The project allows confirming the age gate (settings overlays.confirm_age_gate), as an alcohol brand's client would.

Planted defects:
  1. /services     low-contrast text (axe color-contrast)
  2. /blog         link to a post that returns 404
Must hold: every overlay is recorded with how it was handled, and none of them makes a test fail.
"""
from fastapi import Request
from fastapi.responses import HTMLResponse

from tests.sites.harness import Expect, Planted
from tests.sites.kit import make_app, newsletter, page

SITE = "Hillside Brewery"
NAV = [("/", "Home"), ("/services", "Tours"), ("/shop", "Shop"), ("/blog", "Blog"), ("/contact", "Contact"), ("/tasting", "Tasting")]
app = make_app(SITE)

OVERLAYS = """
<div id="onetrust-banner-sdk" role="region" aria-label="Cookie banner" style="position:fixed;bottom:0;left:0;right:0;background:#fff;
  border-top:2px solid #333;padding:16px;z-index:50"><p>We use cookies to improve your visit.</p>
  <button id="onetrust-accept-btn-handler" type="button">Accept all</button>
  <button id="onetrust-reject-all-handler" type="button">Reject all</button></div>
<div id="agegate" role="dialog" aria-modal="true" aria-labelledby="ag-t" style="position:fixed;inset:0;background:#fff;z-index:60;
  padding:40px"><h2 id="ag-t">Are you 21 or older?</h2><p>You must be of legal drinking age to enter.</p>
  <button type="button" id="ag-yes">Yes, I am 21+</button> <a href="https://www.responsibility.org/">No</a></div>
<div id="chat-widget-intercom" style="position:fixed;right:12px;bottom:90px;width:56px;height:56px;z-index:40">
  <button type="button" aria-label="Open chat" style="width:56px;height:56px;border-radius:28px">?</button></div>
<script>
(function(){
  const has = n => document.cookie.split('; ').some(c => c.startsWith(n + '='));
  const banner = document.getElementById('onetrust-banner-sdk'), gate = document.getElementById('agegate');
  if (has('consent')) banner.remove();
  if (has('age_ok')) gate.remove();
  document.getElementById('onetrust-accept-btn-handler').onclick = () => { document.cookie = 'consent=all; path=/'; banner.remove(); };
  document.getElementById('onetrust-reject-all-handler').onclick = () => { document.cookie = 'consent=none; path=/'; banner.remove(); };
  const yes = document.getElementById('ag-yes'); if (yes) yes.onclick = () => { document.cookie = 'age_ok=1; path=/'; gate.remove(); };
})();
</script>"""

POPUP = """
<div id="nl-popup" role="dialog" aria-modal="true" aria-labelledby="nl-t" hidden style="position:fixed;inset:10%;background:#fff;
  border:2px solid #333;padding:24px;z-index:55"><h2 id="nl-t">Get 10% off your first order</h2>
  <label for="pop-email">Email</label><input id="pop-email" type="email">
  <button type="button" aria-label="Close" id="nl-close">×</button></div>
<script>
setTimeout(() => { if (!document.cookie.includes('nl_seen')) document.getElementById('nl-popup').hidden = false; }, 1000);
document.getElementById('nl-close').onclick = () => { document.cookie = 'nl_seen=1; path=/'; document.getElementById('nl-popup').remove(); };
</script>"""

COUNTRY = """
<div id="geo" role="dialog" aria-modal="true" aria-labelledby="geo-t" style="position:fixed;inset:0;background:#fff;z-index:58;padding:40px">
  <h2 id="geo-t">Choose your country</h2><label for="geo-c">Ship to</label>
  <select id="geo-c" name="country"><option>United States</option><option>Canada</option></select>
  <button type="button" id="geo-go">Continue</button></div>
<script>
if (document.cookie.includes('geo=')) document.getElementById('geo').remove();
document.getElementById('geo-go').onclick = () => { document.cookie = 'geo=us; path=/'; document.getElementById('geo').remove(); };
</script>"""


def P(request, title, body, extra=""):
    return page(request, title, body + OVERLAYS + extra, nav=NAV, site=SITE, footer=newsletter())


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return P(request, "Small-batch beer from the hills", "<p>Visit our taproom, book a tour or order online.</p>", POPUP)


@app.get("/services", response_class=HTMLResponse)
def services(request: Request):
    return P(request, "Brewery tours", '<p style="color:#b8b8b8">Tours run every Saturday at 2 pm.</p>'  # planted: contrast
             '<p>Book at the taproom.</p>')


@app.get("/shop", response_class=HTMLResponse)
def shop(request: Request):
    return P(request, "Shop", "<p>Gift boxes and glassware.</p><ul><li>Gift box - $40</li><li>Pint glass - $12</li></ul>", COUNTRY)


@app.get("/blog", response_class=HTMLResponse)
def blog(request: Request):
    return P(request, "Brew notes", '<p><a href="/blog/spring-ale">Our spring ale</a></p>'
             '<p><a href="/blog/old-recipe">An old recipe</a></p>')  # planted: 404


@app.get("/tasting", response_class=HTMLResponse)
def tasting(request: Request):
    # A popup whose close control is a <p> in its footer (like the-internet's /entry_ad), not a button.
    return P(request, "Tasting menu", "<p>Five beers, one board.</p>" + AD)


@app.get("/blog/spring-ale", response_class=HTMLResponse)
def post(request: Request):
    return P(request, "Our spring ale", "<p>Light, floral and only here until June.</p>")


AD = """<div id="ad" class="modal" style="position:fixed;inset:15%;background:#fff;border:2px solid #333;z-index:57;padding:20px">
  <div class="modal-title"><h2>This is a modal window</h2></div><div class="modal-body"><p>Our tasting menu is back.</p></div>
  <div class="modal-footer"><p style="cursor:pointer" onclick="document.getElementById('ad').remove()">Close</p></div></div>"""


@app.get("/contact", response_class=HTMLResponse)
def contact(request: Request):
    return P(request, "Contact", "<p>Hillside Brewery, 1 Ridge Road. Phone <a href='tel:+15550100'>+1 555 0100</a>.</p>")


RUN = {"crawl_overrides": {"overlays": {"confirm_age_gate": True}}, "exec_overrides": {"overlays": {"confirm_age_gate": True}}}
EXPECT = Expect(defects=[Planted("a11y", "color-contrast", "/services"), Planted("link", "old-recipe", "/blog")],
                verdicts=("ready", "caution", "blocked"))


def extra_checks(run) -> list[str]:
    seen = {o["type"]: o for o in run.app_map.get("overlays", [])}
    problems = [f"overlay '{t}' was not recorded" for t in ("cookie_consent", "age_gate", "country_selector", "chat_widget")
                if t not in seen]
    if "cookie_consent" in seen and not seen["cookie_consent"]["action"].startswith("reject"):
        problems.append(f"cookie banner should be rejected by default, was: {seen['cookie_consent']['action']}")
    if "age_gate" in seen and "confirmed" not in seen["age_gate"]["action"]:
        problems.append(f"age gate should be confirmed (project setting), was: {seen['age_gate']['action']}")
    modal = next((o for o in run.app_map.get("overlays", []) if o["type"] == "modal"), None)
    if not modal or not modal["action"].startswith("closed"):
        problems.append(f"the popup closed by a <p>Close</p> was not dismissed: {modal}")
    problems += [f"{r['test_id']} {r['title']} became a test issue: {r['error_message'][:120]}" for r in run.rows
                 if r["bucket"] == "test_issue"]
    return problems
