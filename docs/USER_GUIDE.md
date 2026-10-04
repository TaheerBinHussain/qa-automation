# User guide: testing a website from the dashboard

Everything below is done in the dashboard at **http://localhost:3000**. Page names are the entries in a project's left
menu (**Overview**, **Setup & scope**, **Requirements**, **Discovery**, **Test cases**, **Runs**, **Reports**,
**Settings**); button labels are written in **bold** exactly as they appear.

Before you start: run `docker-compose up -d` in the project folder so the platform is running, then sign in.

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

## 4. Enter test login details (sites with a login)

1. In **Setup & scope**, card **Credentials**, click **Add credential**.
2. **Name**: e.g. "standard_user". **Type**: **Login form (username + password)**.
3. **Username**, **Password**, **Login page URL** (the page with the login form). Optional: **Success URL contains**
   (e.g. `/inventory` – a part of the address you reach after signing in).
4. **Use for environment**: pick the default environment. Click **Save**.
5. Click **Test login** on the credential: "Credential works — session established" means it can sign in. If it says
   the login needs a one-time code, single sign-on, a CAPTCHA or an emailed link, the platform will not try to get past
   it; use a saved session instead (Type **Playwright storage state (JSON)**, optionally with a **Check page**).

Passwords are encrypted, never shown again, never logged and never sent to the AI.

## 5. Run discovery

1. Open **Discovery** and click **Start discovery**.
2. When it finishes, the **Application Map — pages** card lists every page found; **Inspect** shows a page's elements.
   The map also records the kind of site, overlays it handled, controls that would change data (never clicked), and how
   many pages each template has.

## 6. Generate tests

1. Open **Test cases** and click **Generate test plan**.
2. Leave **Include rule-based baseline coverage** ticked. **Target number of AI tests** and **Focus (optional)** guide the
   AI part. Click **Generate**.
3. New tests appear as drafts. Tests the platform could not ground in what discovery saw are flagged for review.

## 7. Review and approve tests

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

## 9. Decide "needs review" results

When the run finishes, the run page shows **Needs review — your decision** if the platform could not tell whether the
site or the test is wrong.
1. Check each one in the website yourself.
2. Optionally type a **Note**, then click **Site is wrong (defect)** or **Test is wrong (test issue)**.
   **Undo** removes a decision.
3. Click **New report** so the report includes your decisions (shown with your name and the date).

## 10. Download the reports

- On the run page: **Client PDF** (for your client: no internal settings, AI cost or internal runs) and **Full PDF**
  (for your team, with the AI audit trail). **Export JSON** gives the machine-readable report.
- Every report of the project is also on **Reports**, with **Client PDF**, **Full PDF** and **JSON** for each version.

---

## What used to need the API (now in the dashboard)

| Task | Before | Now |
|---|---|---|
| Decide a "needs review" result | not possible at all | **Runs → run → Needs review — your decision** |
| Download the client version of a report | API only (`?audience=client`) | **Client PDF** buttons |
| Cookie-banner choice, age gates, extra popup buttons | API only | **Settings → Discovery & popups** |
| Pages sampled per template, discovery time limit | API only | **Settings → Discovery & popups** |
| The site's own / third-party hosts | API only | **Settings → Discovery & popups** |
| Turn AI off on purpose | only by setting a $0 limit | **Settings → Use AI** |
| Archive / restore a project (frees a plan slot) | API only | **Settings → Archive**, **Projects → Show archived** |
