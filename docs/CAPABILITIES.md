# What the platform can and cannot test

This page is written only from the release bars of October 2026: two rounds, 14 public practice and demo sites the
platform had never seen. Each was run once in safe mode, with no data creation. Every confirmed defect was checked by
hand in a plain browser session that uses none of the platform's code. Full details per site: `docs/RELEASE_BAR.md`.

## Measured results

| Measure | Round 1 (8 sites) | Round 2 (6 sites) |
|---|---|---|
| Sites run / refused | 7 / 1 (invalid certificate) | 5 / 1 (robots.txt forbids crawlers) |
| Confirmed defects (distinct causes), all checked by hand | 73 | 50 |
| **False confirmed defects** | **1 (1.4%)** | **10 (20%)**; 9 on one site, from bugs since fixed |
| Passes that didn't check what their title says | 4 of 386 (1.0%) | 30 of 404 (7.4%); 25 on one site |
| Anything created or changed on a site | nothing | nothing (2 invalid submits rejected by the site) |
| Runs scored that should not have been | 1 (failed login) | 1 (signed-in area silently untested) |
| Demo logins that worked | 1 of 3 (ParaBank; its signed-in pages were then not mapped) | 2 of 4 (one session then lost; the other run never reached the signed-in pages) |
| AI cost | about $0.02 per site | about $0.02 per site |

**The release bar (5 clean unseen sites in a row) was not met in either round.** Every failure was fixed generally, with
a fixture check, but each new site has so far found new platform bugs. **The measured false-defect rate on an unseen
site is between 1% and 20%, and it is not yet stable.**

### Functional coverage (round 2)
Of 188 behavioural tests (navigation, functional, login, validation, error handling…):
- 59% reached a real verdict;
- 10% needed review or were unusable;
- 2% were "not checked";
- 29% were skipped by safe mode.

Only 7 of these tests reported a defect, and only 2 of the 7 were real. The defects the platform finds reliably are
accessibility, security-header, SEO, link and layout problems, not broken behaviour.

## What it tests well

Almost all confirmed defects were of these kinds, and these checked out as real on hand inspection:
- **Accessibility (WCAG 2.1 A/AA):** low contrast, images without text alternatives, links and buttons without names,
  form fields and dropdowns without labels, missing page language, frames without titles, missing keyboard focus.
- **Security headers and transport:** missing clickjacking and MIME-sniffing protection, scripts loaded over `http://`.
- **SEO and metadata:** missing or empty descriptions, no `<h1>`, no viewport tag.
- **Broken links and server errors:** including pages that answer HTTP 500 to signed-out visitors.
- **Layout on small screens:** content wider than a phone screen that makes the page scroll sideways.
- **Page weight, request count and load times** (load times are not judged when the test connection is slow).
- **Pages in any language:** the Japanese site's forms, labels and validation were handled without English.

## How it avoids wrong results

- **A defect must be confirmed twice, a second way, in a fresh browser session.** The broken file is fetched directly,
  the page is loaded by a plain visitor, the audit is measured again, or the whole test is repeated. If the two ways
  disagree, or the test can't safely be repeated (it sends data to a live site), the result is "Not checked", never a
  defect.
- **A pass must observe what its title claims.** These are "Not checked":
  - an image check on a page without images;
  - a signed-in test that ended on a login page;
  - a check that was already true before the click it should confirm.

  A test that only looks at things is titled "shown (behaviour not checked)".
- **A run must be valid before it gets a score.** These cases give "Run not valid" with the reason and no score:
  - signed-in tests on login pages, or a failed test login;
  - tests that never reached their pages;
  - a failing host, or a network too slow;
  - discovery that found nothing;
  - lost page addresses;
  - the report's own counts disagreeing.
- **Nothing is created on a live site:** in safe mode, purchases, uploads, logins with wrong passwords and any form
  submit with valid-looking data are skipped. A small number of submits with deliberately invalid data (an empty form,
  `not-an-email`) are allowed as validation checks: the site is expected to reject them. A site with no server-side
  validation could store such a submit. Checked on all 14 sites: nothing was created.

## What it does not do (tell clients this)

- **Business logic is checked only where the site shows it.** Wrong-but-working behaviour (a link to the wrong page, a
  reversed sort, a typo) is not judged without written requirements. Most confirmed defects are accessibility,
  security-header, SEO and link problems, not functional defects.
- **Functional tests written by the AI are often unusable,** so they are held for review or marked "test issue". They are
  never counted against the site, but they mean functional coverage is thinner than the test count suggests.
- **Signed-in areas depend on the test login working.** When it doesn't, the run says "Run not valid". It does not
  score the public pages alone.
- **Anything that sends data is not tested on a live site** (sign-ups, contact forms, checkouts, payments), unless the
  project allows it for a test environment.
- **Sites with bot protection, an invalid certificate or a robots.txt that forbids crawlers are refused,** with the reason. The platform never tries to get
  past them.
- **Signed-in testing is the weakest part.** Across both rounds, the platform's own login failed or its session was
  lost on 5 of 7 demo-login sites, each for a different reason (all fixed). When signing in fails, the run says "Run
  not valid". When the signed-in area isn't reached, "Not tested" now says so.
- **Accuracy was measured on 14 practice sites, not on client sites.** The release bar (5 clean unseen sites in a row)
  was not met; the false-defect rates above are measurements, not a guarantee.
