"""Fixture: a web app with a login (public marketing pages, a signed-in area behind a session cookie).

The project supplies a test account (form login). Planted defects, only reachable when signed in:
  1. /app/projects    the search box has no label (axe label)
  2. /app/reports     the app's own script throws on load
Also served, for the login-obstacle tests: /mfa/login (one-time code), /sso/login (another domain), /captcha/login,
/magic/login (email link). The test password must never appear in any output.
"""
from urllib.parse import quote

from fastapi import Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from tests.sites.harness import Expect, Planted
from tests.sites.kit import make_app, page

SITE = "TaskHub"
PASSWORD = "Fixture-S3cret!pw"
USER = "qa@taskhub.test"
PUBLIC_NAV = [("/", "Home"), ("/pricing", "Pricing"), ("/login", "Sign in"), ("/app/billing", "Billing")]
APP_NAV = [("/app", "Dashboard"), ("/app/projects", "Projects"), ("/app/reports", "Reports"), ("/app/settings", "Settings"),
           ("/app/billing", "Billing"),
           ("/logout", "Sign out")]
app = make_app(SITE)


def signed_in(request: Request) -> bool:
    return request.cookies.get("session") == "valid-session"


def P(request, title, body, **kw):
    return page(request, title, body, nav=APP_NAV if signed_in(request) else PUBLIC_NAV, site=SITE, **kw)


def guard(request: Request):
    return None if signed_in(request) else RedirectResponse(f"/login?next={quote(request.url.path)}", status_code=302)


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return P(request, "Plan work with TaskHub", "<p>Projects, tasks and reports for small teams.</p>"
             "<p><a href='/pricing'>See pricing</a></p>")


@app.get("/pricing", response_class=HTMLResponse)
def pricing(request: Request):
    return P(request, "Pricing", "<ul><li>Free - 1 project</li><li>Team - $8 per user</li></ul>")


LOGIN_FORM = ('<form method="post" action="{action}"><label for="email">Email</label><input id="email" name="email" type="email" '
              'autocomplete="username" required><label for="password">Password</label><input id="password" name="password" '
              'type="password" autocomplete="current-password" required><button type="submit">Sign in</button></form>')


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, error: str = ""):
    err = '<p role="alert">Wrong email or password.</p>' if error else ""
    return P(request, "Sign in", err + LOGIN_FORM.format(action="/login"))


@app.post("/login")
def login(email: str = Form(""), password: str = Form("")):
    if email == USER and password == PASSWORD:
        r = RedirectResponse("/app", status_code=303)
        r.set_cookie("session", "valid-session", httponly=True)
        r.set_cookie("welcome", "1")  # the first page after signing in loads very slowly (like OrangeHRM's dashboard)
        return r
    return RedirectResponse("/login?error=1", status_code=303)


@app.get("/logout")
def logout():
    r = RedirectResponse("/", status_code=303)
    r.delete_cookie("session")
    return r


@app.get("/app", response_class=HTMLResponse)
def dashboard(request: Request):
    slow = '<img src="/welcome-banner.png" alt="Welcome" width="10" height="10">' if request.cookies.get("welcome") else ""
    resp = guard(request) or P(request, "Dashboard", "<p>3 open tasks, 1 overdue.</p>" + slow)
    resp.delete_cookie("welcome")
    return resp


@app.get("/welcome-banner.png")
async def welcome_banner():
    import asyncio

    await asyncio.sleep(35)  # the page's "load" event comes after any login timeout: success is the address
    from fastapi.responses import Response

    return Response(b"", media_type="image/png")


@app.get("/app/billing", response_class=HTMLResponse)
def billing(request: Request):
    # Like ParaBank: signed out it answers a server error instead of sending the visitor to the login page.
    if not signed_in(request):
        return HTMLResponse("<html><body><h1>Internal error</h1></body></html>", status_code=500)
    return P(request, "Billing", "<p>Your plan: Team, renews monthly.</p>")


@app.get("/app/projects", response_class=HTMLResponse)
def projects(request: Request):
    # Planted defect 1: search input without any label.
    return guard(request) or P(request, "Projects", '<input type="search" name="q" placeholder="">'
                               '<ul><li><a href="/app/projects/1">Website relaunch</a></li>'
                               '<li><a href="/app/projects/2">Mobile app</a></li></ul>')


@app.get("/app/projects/{pid}", response_class=HTMLResponse)
def project(request: Request, pid: int):
    return guard(request) or P(request, f"Project {pid}", "<p>Tasks for this project.</p>")


@app.get("/app/reports", response_class=HTMLResponse)
def reports(request: Request):
    broken = "<script>document.addEventListener('DOMContentLoaded', () => renderChart(window.reportData));</script>"
    return guard(request) or P(request, "Reports", "<p>Weekly progress.</p>", extra_head=broken)  # planted defect 2


@app.get("/app/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    form = ('<form method="post" action="/app/settings"><label for="name">Display name</label><input id="name" name="name">'
            '<button type="submit">Save</button></form>')
    return guard(request) or P(request, "Settings", form)


@app.post("/app/settings", response_class=HTMLResponse)
def settings_save(request: Request, name: str = Form("")):
    return guard(request) or P(request, "Settings saved", "<p>Saved.</p>")


# ---------------- login obstacles (used by tests/test_login_obstacles.py) ----------------
@app.get("/mfa/login", response_class=HTMLResponse)
def mfa_login(request: Request):
    return P(request, "Sign in", LOGIN_FORM.format(action="/mfa/login"))


@app.post("/mfa/login", response_class=HTMLResponse)
def mfa_step(request: Request):
    return P(request, "Two-step verification", '<form method="post" action="/mfa/verify"><label for="otp">Code from your '
             'authenticator app</label><input id="otp" name="otp" inputmode="numeric" autocomplete="one-time-code" '
             'maxlength="6"><button type="submit">Verify</button></form>')


@app.get("/sso/login")
def sso_login(request: Request):
    return RedirectResponse(f"http://localhost:{request.url.port}/idp/authorize?client=taskhub", status_code=302)


@app.get("/idp/authorize", response_class=HTMLResponse)
def idp(request: Request):
    return P(request, "Corporate sign-in", LOGIN_FORM.format(action="/idp/authorize"), noise=False)


@app.get("/captcha/login", response_class=HTMLResponse)
def captcha_login(request: Request):
    return P(request, "Sign in", LOGIN_FORM.format(action="/captcha/login") + '<div class="g-recaptcha" data-sitekey="x"></div>')


@app.get("/magic/login", response_class=HTMLResponse)
def magic_login(request: Request):
    return P(request, "Sign in", '<form method="post" action="/magic/login"><label for="m">Email</label>'
             '<input id="m" name="email" type="email"><button type="submit">Email me a sign-in link</button></form>')


@app.post("/magic/login", response_class=HTMLResponse)
def magic_sent(request: Request):
    return P(request, "Check your inbox", "<p>Check your email: we sent you a magic link to sign in.</p>")


def RUN(base: str) -> dict:
    from app.services.execution.browser import AuthConfig

    return {"auth": AuthConfig(auth_type="form_login", username=USER, password=PASSWORD, login_url=base + "/login",
                               success_url_contains="/app"),
            "has_credentials": True}


EXPECT = Expect(defects=[Planted("a11y", "label", "/app/projects"), Planted("script", "renderChart", "/app/reports"),
                         # signed out, /app/billing answers 500 instead of sending visitors to the login page
                         Planted("link", "billing")],
                verdicts=("ready", "caution", "blocked"))


def extra_checks(run) -> list[str]:
    import json

    problems = []
    billing = next((p for p in run.app_map["pages"] if p["route"] == "/app/billing"), None)
    if not billing or (billing.get("status_code") or 200) >= 400 or not billing.get("requires_auth"):
        state = (billing.get("status_code"), billing.get("requires_auth")) if billing else None
        problems.append(f"a page that fails signed out should be mapped signed in, needing a login: {state}")
    blob = json.dumps({"map": run.app_map, "results": run.results, "rows": run.rows, "insights": run.insights}, default=str)
    if PASSWORD in blob:
        problems.append("the test account's password appears in the output")
    if run.app_map["authentication"]["status"] != "authenticated":
        problems.append(f"discovery did not sign in: {run.app_map['authentication']}")
    protected = [p for p in run.app_map["pages"] if p["route"].startswith("/app")]
    if not protected or not all(p.get("requires_auth") for p in protected):
        problems.append("signed-in pages were not mapped as requiring login")
    return problems
