# What the platform can and cannot test

**This page is written only from the client-delivery proof of October 2026: six runs on five public practice sites.**
- Two sites have documented bugs: saucedemo `problem_user`, and the buggy version of Toolshop (run twice, the second
  time with a fresh login recording).
- Three sites the platform had never seen: rahulshettyacademy.com, qa-practice.razvanvancea.ro and GlobalSQA's XYZ
  Bank.

Every confirmed defect was checked by hand in a plain browser session that uses none of the platform's code. Details
per run, including which fix came after which run: `docs/PROOF_RUNS.md`.

**It is proven on five sites, not on client sites.** Each run found platform bugs, which were fixed generally (with a
fixture check) before the next run. So the numbers below describe the platform as it was during the proof. The fixes
since then are tested on fixtures, not yet on a live site.

## Measured results

| Measure | Result |
|---|---|
| Confirmed defects (distinct causes), all checked by hand | 136 |
| **False confirmed defects** | **14 (10.3%)**: saucedemo 2, Rahul Shetty 2, QA Practice 2, XYZ Bank 8, Toolshop 0 in both runs |
| Passes that didn't check what their title says | **29 of 541 (5.4%)**: 28 from one bug on one site |
| Known functional defects found | saucedemo `problem_user`: 3 of 6 (one only partly). Toolshop: 3 of 5 in run 1, 4 of 5 in run 2 |
| Behavioural tests that reached a real verdict (pass or confirmed defect) | **350 of 402 (87%)** |
| Explored (AI-guided) tests that reached a real verdict | 20 of 20 |
| Anything created on a live (production) site | nothing |
| Runs scored that should not have been | none |
| AI cost (gpt-4o-mini for every stage) | **$0.004–0.019 per run**, $0.055 for all six |

## Signed-in testing

Record login: a person signs in once in a browser shown in the dashboard. The session is checked before and during each
run and, when it has expired, renewed by repeating the recorded steps. No AI is involved.

| Site | Result |
|---|---|
| saucedemo | **Proven.** Held for the whole run; the site ended the session once and the platform renewed it |
| Toolshop, run 1 | The recorded account had been removed by the site. The run was correctly **"Run not valid"**, with no score and a request to record again |
| Toolshop, run 2 | **Proven, thin.** Held for the whole run, but discovery reached only the account page, not its sub-pages |
| QA Practice | **Not proven.** The site keeps the sign-in only in the open page. Supported since, on fixtures only |
| XYZ Bank | **Not proven.** Signed-in pages were reached but judged public, because they render empty when signed out. Fixed since, on fixtures only |
| Rahul Shetty | Not applicable: signing in there creates no session (its shop is public) |

**Clients must know:** signed-in testing worked on 2 of the 4 sites where it applied. Where it can't be done, the
report says "Signed-in area: not tested" or "Run not valid". It never reports public pages as signed-in results.

## What it finds reliably (all hand-checked as real)

- **Functional defects that hold on any site,** found by rule-based checks without AI:
  - sorting that does nothing or runs in reverse;
  - a price filter that does nothing;
  - "Add to cart" buttons that do nothing, or show an error although the item was added;
  - typing in one field that lands in another;
  - "Home" links that lead elsewhere.
- **Accessibility (WCAG 2.1 A/AA):** contrast, missing labels and names, missing page language, missing alt text,
  zoom disabled, no visible keyboard focus.
- **Security headers:** missing nosniff and clickjacking protection.
- **SEO and metadata:** missing description, `<h1>` and viewport tag.
- **Links:** broken images, links answering 404/410, links to missing sections, unknown addresses that don't answer
  404.
- **Layout:** pages that scroll sideways on phone and tablet widths.

## How it avoids wrong results

- **A confirmed defect must be reproduced a second way,** in a fresh browser: the file fetched directly, the check
  measured again on a plain load, or the whole test repeated. If the two disagree, or a test can't safely be repeated
  on a live site, the result is "not checked", never a defect.
- **A pass must have observed what its title claims.** A check that can't judge (fewer than 3 items to sort, say) is
  "not checked", never a pass.
- **A run with no valid session is "Run not valid"** and gets no score.
- **Explored tests are kept only if they pass twice** in fresh browsers. An error message seen while exploring is
  never written down as expected; it's listed for a person to review.

## What it does not do (tell clients this)

- **Business rules it was never told.** Wrong-but-working behaviour (a wrong price, a misspelt label, a category that
  leads nowhere) is not found without written requirements. Toolshop's "Chainsaw" category and saucedemo's
  empty-cart order were missed or not tested for this reason.
- **Explored tests record what the site does.** A test generated while a bug was present can treat that bug as
  correct. Seen in the proof: a Toolshop test made before the fix expects the error message "Subject is required".
  Error messages are kept out of expectations since then, but other wrong behaviour can still be recorded as
  expected. Rule-based checks and written requirements are what find defects.
- **Data-creating flows on a live site:** sign-ups, contact forms, checkouts and payments are skipped. Forms with
  invalid data are still tested, but nothing they send leaves the browser. Full coverage needs a test site with data
  creation allowed; purchases need explicit permission and test payment details.
- **Bot protection, robots.txt bans, one-time codes and CAPTCHAs** are respected, never worked around. The report
  says what was not tested.
- **Signed-in testing worked on 2 of 4 proof sites** (see above).
- **Accuracy on client sites is not measured.** 10% false confirmed defects is the measured rate on five practice
  sites with the platform as it was then. Each false defect's cause has been fixed since, but newer sites have found
  new causes every time.
