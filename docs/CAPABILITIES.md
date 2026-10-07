# What the platform can and cannot test

This page is for clients. It is written from two sources: the platform's own proof suite, nine local test sites built
with known defects and known "noise", and a pilot on five public practice sites with documented defects
(October 2026). On every proof site the platform must find exactly the planted defects and report **zero false
failures**, and on the site designed to be untestable it must say so instead of guessing. The suite runs on every code
change.

| Kind of site (fixture) | What it contains | Result |
|---|---|---|
| Online store, not Shopify | product pages, cart, checkout with a card form, contact form | 4 of 4 planted defects found; checkout never submitted |
| Blog on a CMS (WordPress-like) | theme script error on every page, 300 posts in the sitemap, an endless calendar, session ids in links, a page the host answers with its "503 Application error" page | 3 of 3 found; site-wide error reported once with all its pages; 300 posts counted but only sampled; the host's error page is never audited |
| Single-page app | `#/` routes, content rendered after load, a web component (shadow DOM), an embedded frame, infinite scroll | 3 of 3 found; a data-changing button labelled in French was never pressed |
| Marketing site with overlays | cookie banner, age gate, newsletter popup, country selector, chat widget, a popup closed by a plain-text "Close" | 2 of 2 found; every overlay recorded and handled; none caused a failure |
| Web app with a login | public pages and a signed-in area; one-time-code, single sign-on, CAPTCHA and email-link logins | 2 of 2 found (both only visible when signed in); the password never appears in any output |
| Arabic, right-to-left site | no English anywhere; missing pages answer "200 OK"; a table overflowing a phone screen to the left | 3 of 3 found; Arabic buttons, labels and validation handled without English |
| Shop app with a browser-side login (like saucedemo) | pages served with HTTP 404 that the app still shows, a cart icon without a link address, checkout reached only by buttons and a form, files from a CDN host, script validation, a form that loses a field's value | 3 of 3 found; every checkout step discovered; signed-in pages recognised; the 404 status reported once |
| Shop with an API list (like automationexercise) | prices in plain text, unknown addresses sent to the home page, JSON served as a web page, an endpoint answering 405, a self-rotating carousel, an accordion | 1 of 1 found; no false broken links; endpoints not treated as pages; carousel and accordion not mistaken for filters or scroll links |
| Site behind bot protection | every page is a Cloudflare-style challenge | **No verdict**, with the reason; nothing mapped, no defect reported. Every other fixture page carries Cloudflare's passive script and is tested normally |

## Pilot on public practice sites (October 2026)

Five sites built for testing practice, run through the dashboard pipeline in safe mode, each at most twice after its
fixes. Every problem the pilot exposed was fixed in general terms and added to the proof suite (62 in total).

| Site | What the platform found | Limits seen |
|---|---|---|
| the-internet.herokuapp.com | every documented defect it can observe: broken images, a script error, links to 404/500 pages, dead menu links, profile links to 404s | random demo content is left to "needs review", never confirmed |
| saucedemo.com (two users) | products that cannot be added to the cart, broken sorting, names made of spaces accepted (for review); header, focus, contrast and heading findings | completing an order is a purchase: never done on a live site |
| practicesoftwaretesting.com (buggy version) | the planted broken images and accessibility defects | defects visible only to a person (wrong link targets, reversed sort, typos) were not reached |
| automationexercise.com | accessibility, page weight, mixed content, unknown addresses answered with the home page | sign-up, login, contact and checkout create data: skipped on a live site |

## What the platform tests reliably

- **Any kind of site**: online stores (any platform, with or without product markup), CMS sites and blogs, marketing
  sites, documentation, and web apps, including single-page apps with `#/` routes. It recognises the kind of site from
  its structure and only proposes tests that fit: no cart or checkout tests on a site without a shop.
- **Discovery that reaches what visitors reach**: icon links without a link address, buttons that navigate by script,
  and each step of a multi-step form (filled with sample values while every data-changing request is blocked). What a
  form says when it is sent empty, or when it rejects complete input, becomes a test.
- **Signed-in areas** with a test account or a saved signed-in session, including apps that check the session in the
  browser; pages that need a login are recognised by opening them as a signed-out visitor. Sessions are reused only while
  the site still accepts them. Credentials and session values never appear in reports or logs.
- **Any language**, including right-to-left scripts. Validation is checked through the browser's own validity state
  and the page's own messages; expected texts are only ever taken from what the site actually shows.
- **Large sites**: pages built from the same template (product pages, blog posts) are sampled, not crawled one by
  one. The report says how many pages and templates were found and how many were tested.
- **Real defects only**: a failure is confirmed only by direct evidence: the site's own server error, the site's own
  script error, an objective audit finding, or a check that failed twice. Errors from third-party scripts, ads,
  analytics and chat widgets are recorded but never counted against the site, nor are errors that follow from something
  the platform itself blocked. Errors a page shows on every load are reported once, as a site-wide finding listing every
  page they appear on. Errors that come and go are never counted. A page the host answered with its own error page
  (overloaded, restarting) is never audited and its failures count as environment problems.
- **Standard audits**: accessibility (WCAG 2.1 A/AA), performance budgets (timings are the middle of three loads; loads
  answered with a server error are dropped; on a slow test connection timings are not judged, and the report says so),
  SEO and metadata, security headers, broken links (including "not found" pages that answer 200, when the site has a
  recognisable not-found page), images (an image still loading on a slow host is not "broken"), layout on phone, tablet
  and wide screens, and keyboard access.
- **Files and data from other hosts**: fonts, styles, scripts and images from CDNs load the way a visitor's browser
  loads them, and pages may reach their own sister hosts (api.example.com for shop.example.com) for data. Page visits
  to other hosts, trackers and advertising stay blocked. The report lists every host used.
- **Browsers and screen sizes**: Chromium, Firefox and WebKit (Safari's engine), at desktop, tablet and phone sizes,
  as selected per project. A defect seen in several browsers is counted once.
- **Projects that keep up**: when discovery runs again, rule-based tests nobody edited are refreshed or retired to match
  the site and the platform's latest rules; tests people wrote or edited are never changed.

## What the platform does not do, and what the report says instead

| Situation | What happens |
|---|---|
| Bot protection, firewall challenges, CAPTCHAs | Detected and reported as **Environment / Blocked**, with the vendor or reason. The platform never tries to get past them. A vendor's passive script on a normal page is not a challenge. Ask the site owner to allow the test traffic, or test a staging site. |
| Logins needing a one-time code, single sign-on, a CAPTCHA or an emailed link | Affected tests are **Blocked** with the reason. Provide a saved signed-in session or a test account without that step. A wrong login page address is named as such. |
| Purchases and payments | **Never completed** on a live site (a checkout step that only asks for a name or address is not a purchase; "Place order", "Pay", "Finish" are). Only possible on a test or staging site whose project explicitly allows it, with test payment details. |
| Anything that creates data on a live site (sign-ups, messages, accounts) | Skipped on production sites unless the project opts in; form submissions per run are capped; a test that may have sent something is never retried. |
| Pages behind interactions the platform cannot see (e.g. after a real payment, in an email) | Not tested; listed under "Not tested". |
| A single-page app's "not found" view that answers HTTP 200 for one route | Not detected as a broken page unless the site has a recognisable not-found page. |
| Very large sites | Sampled per template; page-specific content on unsampled pages is not checked (stated in the report). |
| Visual design, wording, wrong-but-working behaviour (a link to the wrong page, a reversed sort), business rules nobody wrote down | Not judged automatically. Expected behaviour comes from what the site shows and from requirements you upload; inferred expectations are marked for review, never confirmed. |
| Browsers, screen sizes or audits not selected for the project | Listed under "Not tested" in every report. |

## Every report states

- what was covered (pages, templates, browsers, screen sizes, audits);
- what was skipped and why (safe mode on a live site, payments, logins the platform cannot complete);
- what could not be evaluated (bot protection, a slow test connection, test issues, open questions), separately from
  confirmed defects;
- which other hosts supplied files or data;
- who confirmed authorisation to test the site, and when.
