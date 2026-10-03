# What the platform can and cannot test

This page is for clients. It is written from the platform's own proof suite: seven local test sites, each built with
known defects and known "noise" (third-party scripts and trackers that fail, popups, flaky scripts). On every site the
platform must find exactly the planted defects and report **zero false failures**, and on the site designed to be
untestable it must say so instead of guessing. The suite runs on every code change.

| Kind of site (fixture) | What it contains | Result |
|---|---|---|
| Online store, not Shopify | product pages, cart, checkout with a card form, contact form | 4 of 4 planted defects found; checkout never submitted |
| Blog on a CMS (WordPress-like) | theme script error on every page, 300 posts in the sitemap, an endless calendar, session ids in links | 3 of 3 found; site-wide error reported once with all its pages; 300 posts counted but only sampled |
| Single-page app | `#/` routes, content rendered after load, a web component (shadow DOM), an embedded frame, infinite scroll | 3 of 3 found; a data-changing button labelled in French was never pressed |
| Marketing site with overlays | cookie banner, age gate, newsletter popup, country selector, chat widget | 2 of 2 found; every overlay recorded and handled; none caused a failure |
| Web app with a login | public pages and a signed-in area; one-time-code, single sign-on, CAPTCHA and email-link logins | 2 of 2 found (both only visible when signed in); the password never appears in any output |
| Arabic, right-to-left site | no English anywhere; missing pages answer "200 OK"; a table overflowing a phone screen to the left | 3 of 3 found; Arabic buttons, labels and validation handled without English |
| Site behind bot protection | every page is a Cloudflare-style challenge | **No verdict**, with the reason; nothing mapped, no defect reported |

## What the platform tests reliably

- **Any kind of site**: online stores (any platform), CMS sites and blogs, marketing sites, documentation, and web
  apps, including single-page apps. It recognises the kind of site from its structure and only proposes tests that fit:
  no cart or checkout tests on a site without a shop.
- **Any language**, including right-to-left scripts. Validation is checked through the browser's own validity state,
  and expected texts are only ever taken from what the site actually shows.
- **Large sites**: pages built from the same template (product pages, blog posts) are sampled, not crawled one by
  one. The report says how many pages and templates were found and how many were tested.
- **Real defects only**: a failure is confirmed only by direct evidence: the site's own server error, the site's own
  script error, an objective audit finding, or a check that failed twice. Errors from third-party scripts, ad pixels,
  analytics and chat widgets are recorded but never counted against the site. Errors a page shows on every load are
  reported once, as a site-wide finding listing every page they appear on. Errors that come and go are never counted.
- **Standard audits**: accessibility (WCAG 2.1 A/AA), performance budgets (timings are the middle of three loads, so
  one slow load is not a finding), SEO and metadata, security headers, broken links (including "not found" pages that
  answer 200), images, layout on phone, tablet and wide screens, and keyboard access.
- **Signed-in areas** with a test account or a saved signed-in session (stored encrypted, checked before use, never
  shown in reports or logs).
- **Browsers and screen sizes**: Chromium, Firefox and WebKit (Safari's engine), at desktop, tablet and phone sizes,
  as selected per project. A defect seen in several browsers is counted once.

## What the platform does not do, and what the report says instead

| Situation | What happens |
|---|---|
| Bot protection, firewall challenges, CAPTCHAs | Detected and reported as **Environment / Blocked**, with the vendor or reason. The platform never tries to get past them. Ask the site owner to allow the test traffic, or test a staging site. |
| Logins needing a one-time code, single sign-on, a CAPTCHA or an emailed link | Affected tests are **Blocked** with the reason. Provide a saved signed-in session or a test account without that step. |
| Purchases and payments | **Never completed** on a live site. Only possible on a test or staging site whose project explicitly allows it, with test payment details. |
| Anything that creates data on a live site (sign-ups, messages, accounts) | Skipped on production sites unless the project opts in; form submissions per run are capped; a test that submits a form is never retried. |
| Pages behind interactions the platform cannot see (e.g. after a real payment, in an email) | Not tested; listed under "Not tested". |
| Very large sites | Sampled per template; page-specific content on unsampled pages is not checked (stated in the report). |
| Visual design, wording quality, business rules nobody wrote down | Not judged automatically. Expected behaviour comes from what the site shows and from requirements you upload. |
| Browsers, screen sizes or audits not selected for the project | Listed under "Not tested" in every report. |

## Every report states

- what was covered (pages, templates, browsers, screen sizes, audits);
- what was skipped and why (safe mode on a live site, payments, logins the platform cannot complete);
- what could not be evaluated (bot protection, test issues, open questions), separately from confirmed defects;
- who confirmed authorisation to test the site, and when.
