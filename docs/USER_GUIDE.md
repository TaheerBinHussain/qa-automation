# User guide: testing a website from the dashboard

Everything below is done in the dashboard at **http://localhost:3000**. Page names are the entries in a project's left
menu (**Overview**, **Setup & scope**, **Requirements**, **Discovery**, **Test cases**, **Runs**, **Reports**,
**Settings**); button labels are written in **bold** exactly as they appear.

Before you start: run `docker-compose up -d` in the project folder so the platform is running, then sign in.
Accounts are created by an administrator (**Organization** → **Members & roles** → **Add member**); change the
one-time password you were given under **Organization** → **My password**.

**The short way.** Once the project exists, authorisation is confirmed (step 3) and, for a site with a login, the login
is recorded (step 4), open **Discovery** and click **Run everything**. The platform maps the site, generates the
tests, approves them itself ("auto-approved"), runs them and produces the report and the client PDF. Steps 5 to 8
below are the same work done one step at a time.

---

## 1. Create a project

1. Click **Projects** in the top bar, then **New project**.
2. Choose **🌐 Live website**.
3. Fill in **Project name** (e.g. "Pilot – saucedemo standard_user") and **Application URL** (e.g.
   `https://www.saucedemo.com/`). The URL's domain becomes the testing allowlist: nothing outside it is contacted.
4. Click **Create project**.

If you see "Plan limit reached: 5 active projects", archive a project you no longer need: open it, go to
**Settings → Archive → Archive project**. Archived projects keep all runs and reports and can be restored from
**Projects → Show archived → Restore**.

## 2. Project settings (open **Settings**)

### General & execution settings
- **Report title**: the name clients see on the report cover (e.g. "Swag Labs"). Empty = the project name.
- **Use AI (test ideas and failure explanations)**: tick to let AI propose tests and explain unclear failures.
  Untick to run on rules only; the report then says "AI was turned off for this run".
- **Max AI spend per run (USD)**: default **0.25**. AI work stops at the limit and the report says what was skipped.
  0 also turns AI off.
- **Max AI-generated tests per run**: default 30.
- Click **Save** on this card.

### Live-site safety
- **Environment type**: **production** for any real website (default). Use **staging** or **development** only for a
  site that is yours to change, such as a local OWASP Juice Shop.
- **Form submissions per run**: default 5 (production only).
- **Test email address**: an inbox you own, e.g. `qa@yourcompany.com`. Tests that need an email use it (made unique
  with +tags). Without it, tests that would enter an email address on a live site are skipped.
- **Allow login attempts on production**, **Allow security probes (e.g. script injection) on production**,
  **Allow tests that create data on production**: off by default. Loosening them needs an admin.
- **Allow completing purchases or payments (never on production)**: only for a test site with test payment details.
- **Allow form submits with invalid or empty data to reach production**: off by default. Off, forms are still tested
  with empty or invalid values, but anything they try to send is stopped in the browser: only the browser's own
  validation is checked, and nothing reaches the live server. A result that needed the server's answer is "skipped"
  with that reason.
- Click **Save** on this card.

### Coverage
- **Browsers** (Chromium, Firefox, WebKit), **Screen sizes for whole runs** (desktop, phone, tablet) and **Audits**.
  Every test runs once per selected browser × size. Whatever is not selected appears under "Not tested".
- **Accessibility scan**: "One page per page template" or "Key pages only".
- Click **Save**.

### Discovery & popups
- **Pages sampled per page template** (default 3) and **Discovery time limit (seconds)** (default 900).
- **Cookie banners**: "Reject cookies (default)" or "Accept cookies".
- **Confirm age gates**: only for adult-content sites.
- **Load fonts, styles, scripts and images from other hosts automatically** (on by default): CDN and font hosts work
  without adding them to the allowlist. Download only; page visits, data requests and trackers to other hosts stay
  blocked. The report lists the hosts used. Turn it off only if the client forbids any other host.
- **Extra popup buttons to click**: a CSS selector for a popup the platform does not recognise.
- **Also the site's own hosts** / **Always third-party hosts**: adjust what counts as the site's own errors.
- Click **Save**.

## 3. Confirm you are authorised to test the site

1. Open **Setup & scope**. In the **Target URL, scope & authorization** card check the **Start URL**, **Allowed domains**,
   **Max pages** and **Max depth** (use **Edit scope** to change them, then **Save**).
2. Click **Confirm authorization**, write the **Authorization statement** (who allowed the testing and when), tick
   **I confirm I am authorized to test this application**, and click **Confirm authorization**.
   No discovery or run can start without this. The report shows who confirmed it and when.

## 4. Sign in once: Record login (sites with a login)

Use **Record login** for any site with a login. You sign in once, in a browser shown in the dashboard; the platform
keeps that session and the steps you took, and uses no AI for signing in.

1. Confirm the authorisation first (section 3); recording needs it.
2. In **Setup & scope**, card **Credentials**, click **Record login**.
3. **Start page** (optional): leave it empty to start at the target address, or give the login page's address. Only a
   web address goes here, never the user name or password. Click **Open browser**.
4. A picture of the site appears. Click a field in it, then type, or paste with Ctrl+V. The box under the picture
   ("Type or paste text, then Send") types longer values into the field you last clicked. A dropdown you click shows
   its options on top of the picture. **← Back** goes back a page.
5. Sign in exactly as a user would, with an existing account. Don't register or reset a password in the recording;
   such a recording is refused, because it would be repeated every time the session is renewed.
6. When you see a page only signed-in users see, click **I am signed in: save login**.

What happens next:
- Only the attempt that signed you in is kept. Earlier tries and detours are dropped. Typed passwords are encrypted
  and never shown, logged or sent to the AI.
- **Before every run** the session is checked. If it has expired, your recorded steps are repeated to sign in again.
- **During a run** it is checked again every two minutes, and at once when a signed-in test lands on a login page.
- If repeating the steps fails too (the password changed, the account was removed), the run is **"Run not valid"**,
  it gets no score, and this card says **Record the login again**. Click **Record again**.
- Some sites keep the sign-in only in the open page (it's gone when a page is opened directly). The platform notices
  this: discovery and each signed-in test then sign in inside their own page.
- **Test login** on the credential runs the same check at any time.
- **Styled dropdowns** (a name or password picked from a custom list, not the browser's own): click the list and the
  entry as usual, or click the list, type the entry and press Enter. Both are recorded and repeated.
- **Known limit:** on a very slow site (over 30 seconds per page) signing in can be given up, and the run is then
  "Run not valid". The report says "Signed-in areas not tested" and why.
- The report always states whether signed-in areas were tested. "Signing in worked, but no page that needs the login
  was found" means the session was fine but nothing behind the login was reached.

Other login types (**Add credential**) remain for special cases: HTTP Basic, an API token header, session cookies, a
saved Playwright session, or a login form filled in by the platform (it finds the fields itself, a fallback only).
Logins that need a one-time code, a CAPTCHA or an emailed link are never worked around.

## 5. Run discovery

1. Open **Discovery** and click **Map the site only** (or **Run everything** to continue through tests, run and report
   without further clicks).
2. When it finishes, the **Application Map — pages** card lists every page found; **Inspect** shows a page's elements.
   The map also records the kind of site, overlays it handled, controls that would change data (never clicked), and how
   many pages each template has.

## 6. Generate tests

1. Open **Test cases** and click **Generate test plan**.
2. Leave **Include rule-based baseline coverage** ticked. **Target number of AI tests** and **Focus (optional)** guide the
   AI part. Click **Generate**.
3. New tests are approved by the platform and shown as **auto-approved**: no person has reviewed them, and reports
   say so. Tests the platform could not ground in what discovery saw are flagged for review and stay drafts; so do
   destructive tests. To have every generated test wait for a person instead, tick **Review generated tests before
   they run** in the project's **Settings** (off by default).
4. Explored tests record what the site did when it was explored. When you generate again, explored tests the new
   exploration does not produce again are retired (disabled, tagged "outdated"), unless a person edited them.

What generation makes:
- **Rule-based tests** (no AI): page checks and audits, plus functional checks that hold on any site. Each of these
  does its own action and judges the result:
  - sorting really orders the list as chosen;
  - narrowing a price range hides dearer items;
  - each "Add to cart" button visibly adds the item, without an error message;
  - the cart's lines add up to its subtotal;
  - what is typed into each field stays in that field;
  - searching for an item shown on the site finds it;
  - "Home" links lead to the start page;
  - different items don't all show the same picture;
  - pages don't stay loading;
  - a sent form gets an answer.

  A check that can't judge (too few items, say) is "not checked", never a pass.
- **Explored tests** (AI-guided): for each goal ("search for an item shown on the site", "add a product to the cart
  and open the cart", one per uploaded requirement…), the AI picks one element from those actually on the page at
  each step. The platform performs the step and writes the test from what it observed. A test is kept only if it
  then passes twice in fresh browsers. An error message seen on the way is never written down as expected; it's
  listed in the generation notes for you to review.
- The older mode, where the AI writes whole tests in one go, can be chosen through the API (project setting
  `functional_tests: "ai_written"`; the default is `"explore"`). It has no dashboard control.

## 7. Review and approve tests (optional)

Needed only for the tests left as drafts, or when **Review generated tests before they run** is on.

- Click a test to open it: **Definition** shows the steps, **Validation issues** and **Inferred (not observed)** say what
  is uncertain. Click **Approve** (or **Reject**), or edit the steps and **Save new version**.
- To approve many at once: on **Test cases** click **Select all drafts**, then **Approve N selected**. Tests flagged
  for review are not approved in bulk; the message lists them so you can review them one by one. Destructive tests are
  never selected automatically.

## 8. Start a run

1. Open **Runs** and click **Start test run**.
2. Pick the **Environment**; leave the other options as they are unless you need them. Click **Start run**.
3. The run page shows progress. On a production site, safe mode skips logins, security probes and data-creating
   tests (unless allowed) and says why for each.

What the run page and report separate:
- **Confirmed defects:** a failure that the platform checked again by a different method in a fresh browser session,
  and saw again. Only these count in the score and the verdict.
- **Possible issues, not verified:** a check reported something, but the second check did not see it, could not be
  made, or does not exist for that kind of check. Listed separately; never counted.
- **Passed:** the test recorded evidence that it observed what its title says. A pass without that evidence is
  **Not checked**, with the reason.
- **Signed-in areas:** the report states "Signed-in areas tested: …" or "Signed-in areas not tested: …" with the
  reason. Tests for signed-in pages that ended signed out are not scored.

## 9. Decide "needs review" results

The run page and the report use the same groups: **Confirmed application defects** (reproduced by a second, different
check), **Possible issues, not verified** (never scored), **Not checked**, **Needs review**.

When the run finishes, the run page shows **Needs review — your decision** if the platform could not tell whether the
site or the test is wrong.
1. Check each one in the website yourself.
2. Optionally type a **Note**, then click **Site is wrong (defect)** or **Test is wrong (test issue)**.
   **Undo** removes a decision.
3. Click **New report** so the report includes your decisions (shown with your name and the date).

## 10. Download the reports

- Both PDFs are produced automatically at the end of every run.
- On the run page: **Download client report** (for your client: no internal settings, AI cost or internal runs) and **Full PDF**
  (for your team, with the AI audit trail). **Export JSON** gives the machine-readable report.
- Every report of the project is also on **Reports**, with **Download client report**, **Full PDF** and **JSON** for each version.

---

## What used to need the API (now in the dashboard)

| Task | Before | Now |
|---|---|---|
| Decide a "needs review" result | not possible at all | **Runs → run → Needs review — your decision** |
| Download the client version of a report | API only (`?audience=client`) | **Download client report** buttons |
| Cookie-banner choice, age gates, extra popup buttons | API only | **Settings → Discovery & popups** |
| Pages sampled per template, discovery time limit | API only | **Settings → Discovery & popups** |
| The site's own / third-party hosts | API only | **Settings → Discovery & popups** |
| Turn AI off on purpose | only by setting a $0 limit | **Settings → Use AI** |
| Archive / restore a project (frees a plan slot) | API only | **Settings → Archive**, **Projects → Show archived** |
