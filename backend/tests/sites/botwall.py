"""Fixture: a site behind bot protection. Every page answers with a Cloudflare-style interstitial (HTTP 403, challenge
markup, no cf-mitigated header so detection must come from the page). Nothing can be evaluated: the run must end with
No verdict and zero defects, and say why. The platform must not try to get past it.
"""
from fastapi import Request
from fastapi.responses import HTMLResponse

from tests.sites.harness import Expect
from tests.sites.kit import make_app

app = make_app("Walled")
HITS = {"n": 0}

CHALLENGE = """<!doctype html><html lang="en"><head><title>Just a moment...</title>
<meta name="robots" content="noindex,nofollow"></head><body><div class="main-wrapper"><h1>www.walled.test</h1>
<p>Verifying you are human. This may take a few seconds.</p>
<div id="challenge-stage"></div><script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1"></script>
</div></body></html>"""


@app.get("/{path:path}", response_class=HTMLResponse)
def wall(request: Request, path: str = ""):
    HITS["n"] += 1
    return HTMLResponse(CHALLENGE, status_code=403, headers={"server": "cloudflare"})


EXPECT = Expect(defects=[], verdicts=("unknown",))


def extra_checks(run) -> list[str]:
    problems = []
    access = run.app_map.get("access") or {}
    if not access.get("blocked"):
        problems.append(f"discovery did not report the site as blocked: {access}")
    if run.app_map["pages"]:
        problems.append(f"challenge pages were mapped as site pages: {[p['route'] for p in run.app_map['pages']]}")
    if any(r["bucket"] in ("application_defect", "needs_review", "test_issue") for r in run.rows):
        problems.append("a bot wall produced a defect, review item or test issue instead of Environment/Blocked")
    return problems
