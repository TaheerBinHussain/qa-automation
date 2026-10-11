# What the platform can and cannot test

**This page is written only from real proof runs.** The newest and strictest is the final proof of 11 October 2026:
ten runs on ten public practice sites the platform had never seen, in live-site safe mode, with every confirmed
defect and every pass checked by hand afterwards. Details per run: `docs/PROOF_RUNS.md`.

**It is proven on practice sites, not on client sites.** Each round found platform bugs. Those of round 1 were fixed
generally, with tests, before round 2; those found in round 2 are listed below as open.

## Final proof (October 2026, ten new sites)

| Measure | Round 1 (5 sites) | Round 2 (5 other sites) |
|---|---|---|
| Confirmed defects (distinct causes), all checked by hand | 44 | 54 |
| **False confirmed defects** | **0** | **0** |
| Passes, all checked by hand | 312 | 336 |
| **Passes that did not prove what their title says** | 6 (the behaviour was right, the recorded evidence incomplete; 1 wrongly titled) | **1** (plus 1 partly evidenced) |
| **Sign-in, where a login was recorded** | worked on 2 of 3 | worked on 2 of 3 |
| Runs with tests behind the login | 1 | 0 |
| Results left for a person to decide | 2 | 3 |
| Anything created on a live site | nothing | nothing |
| AI cost per run (gpt-4o-mini) | $0.001–0.007 | $0.001–0.004 |

**Is it ready to deliver without a person checking? No.** What is still missing:
- **Sign-in failed on 2 of 6 sites** with a recorded login. One cause (logins picked from styled dropdowns) is fixed.
  The other (a very slow site) is not. When sign-in fails the report says "Run not valid" and "Signed-in areas not
  tested"; it never scores signed-in tests that ran signed out.
- **Little was tested behind the login:** on 3 of the 4 sites where sign-in worked, the platform found no page that
  needs the login, and said so in the report.
- **One pass in round 2 proved nothing:** the validation-message check accepted an information box that was already
  on the page. Not fixed.
- **The contrast verifier cannot read `oklch()` colours.** On a site that uses them it confirms contrast findings
  without really measuring. Not fixed. (The one such finding in the proof was real.)
- **A few results still need a person** ("needs review"), and single-page apps are mapped thinly (1–2 pages on two
  of the sites).

What the proof does support: **in 98 confirmed causes on ten unseen sites, none was false.** Findings a second check
could not reproduce (53 in all) were listed apart as "Possible issues, not verified" and never scored.

## Earlier proof (six runs on five sites, before independent verification)

The numbers in the next two sections are from the earlier client-delivery proof (saucedemo, Toolshop twice, Rahul
Shetty, QA Practice, XYZ Bank). They describe the platform before the verification and evidence rules existed.

### Measured results (earlier proof)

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

### Signed-in testing (earlier proof)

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

- **A confirmed defect must be reproduced a second way,** in a fresh browser, by a different method: the file
  fetched directly, the element read directly, a real sideways scroll, a plain request for the headers. Only
  reproduced findings are "confirmed". Everything else (not reproduced, could not be repeated safely on a live site,
  or no second method exists, as for load times) is a **"Possible issue, not verified"**: listed in its own section
  and never part of the score or the verdict.
- **A pass must have recorded evidence of what its title claims** (the value read, the status answered, "is not
  shown"). A check that can't judge (fewer than 3 items to sort, say), or a pass with only "the page loaded" on
  record, is "not checked", never a pass.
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
- **Signed-in testing is not dependable yet:** in the final proof the sign-in worked on 4 of 6 sites, and tests behind
  the login ran on 1 (see the top of this page).
- **Accuracy on client sites is not measured.** 0 false confirmed defects in 98 is the measured result on ten practice
  sites. Every proof round so far has still found new platform bugs of other kinds.
