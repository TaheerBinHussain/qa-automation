# What the platform can and cannot test

This page is written only from the release bar of October 2026: eight public practice and demo sites the platform had
never seen, each run once in safe mode with no data creation. Every confirmed defect was checked by hand in a plain
browser session that uses none of the platform's code. Full details per site: `docs/RELEASE_BAR.md`.

## Measured results

| Measure | Result |
|---|---|
| Sites | 8 (store, catalogue, blog, web app with demo login ×2, single-page app, Japanese site, banking app); 7 ran, 1 was refused (invalid certificate) |
| Confirmed defects (distinct causes) | 73, all checked by hand |
| **False confirmed defects** | **1 of 73 (1.4%)**, on the first site. **0 of 61** on the six sites run after its fix |
| Passes that didn't check what their title says | 4 of 386 (1.0%), each fixed afterwards |
| Anything created or changed on a site | nothing |
| Runs scored that should not have been | 1 (a failed login, on the fourth site); fixed. Since then, invalid runs got "Run not valid" and no score |
| The release bar (5 clean unseen sites in a row) | **not met.** The last five were: failed, failed, met (refused), met, met. More unseen sites are needed to show it |
| AI cost | about $0.02 per site |

## What it tests well

The defects it confirmed were all of these kinds, and all checked out as real:
- **Accessibility (WCAG 2.1 A/AA):** low contrast, images without text alternatives, links and buttons without names,
  form fields and dropdowns without labels, missing page language, frames without titles, missing keyboard focus.
- **Security headers and transport:** missing clickjacking and MIME-sniffing protection, scripts loaded over `http://`.
- **SEO and metadata:** missing or empty descriptions, no `<h1>`, no viewport tag.
- **Broken links and server errors:** including pages that answer HTTP 500 to signed-out visitors.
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
- **Nothing is created on a live site:** form submissions, purchases, logins with wrong passwords and uploads are
  skipped in safe mode. Checked on all eight sites.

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
- **Sites with bot protection or an invalid certificate are refused,** with the reason. The platform never tries to get
  past them.
- **Accuracy was measured on 8 practice sites, not on client sites.** The release bar (5 clean unseen sites in a row)
  was not met; the false-defect rate above is the best current estimate, not a guarantee.
