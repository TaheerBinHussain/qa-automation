# Pilot expectations

What the platform should report on each pilot site, written **before** any run, from each site's own documentation
or public write-ups. After each run the scorecard compares the stored results against this page.

Conventions
- **Known defect**: deliberate, documented by the site's authors (or reproduced and published by testers).
- **Should be clean**: pages with no documented problem. Anything the platform reports there is checked by hand; it
  is either a real (undocumented) issue or a false failure.
- **Not tested / blocked**: what the report should list, with the reason, instead of guessing.
- **Safe mode** = environment type *production* with the default safety settings, unless stated otherwise.

---

## 1. the-internet.herokuapp.com

Source: [saucelabs/the-internet](https://github.com/saucelabs/the-internet) (route list and `server.rb`).
A collection of ~45 small example pages, each built around one UI or testing problem.

**Known deliberate defects the platform can observe**
| Page | Defect | Expected finding |
|---|---|---|
| `/broken_images` | 2 of 3 images point to missing files | images audit: broken images (first-party) |
| `/javascript_error` | a script error is thrown on load | page-load test: uncaught first-party script error |
| `/status_codes` | links to `/status_codes/404` and `/status_codes/500` | broken-links audit: 404 and 500 links |
| `/disappearing_elements` | the menu randomly has 4 or 5 items; its "Gallery" link leads to a 404 | broken link (only when the item is shown: may be **Intermittent** → needs review) |
| `/typos` | random typo ("won,t") | not detectable as a defect without a spec; at most needs review |
| `/forgot_password` | submitting the form returns *Internal Server Error* on the public host (no mail server) | not tested in safe mode (it submits a form); if allowed, an HTTP 500 defect |
| `/slow` | a deliberately slow request | possibly a performance finding |

**By design, not defects**: `/notification_message` (random message), `/dynamic_content` (random text and images),
`/shifting_content`, `/entry_ad` (popup on first visit: should be handled as an overlay), `/exit_intent`,
`/large` (very large DOM), `/infinite_scroll`, `/floating_menu`, `/challenging_dom`, `/abtest` (random variant).
Random content must **not** become a confirmed defect; at most *needs review* or *intermittent*.

**Should be clean**: the home page, `/checkboxes`, `/dropdown`, `/inputs`, `/hovers`, `/tables`, `/frames`,
`/windows`, `/key_presses`, `/horizontal_slider`, `/context_menu` (behaviour), apart from generic accessibility and SEO
findings the platform may report for the whole site (no `lang`, missing meta descriptions); check those by hand.

**Not tested / blocked**
- `/basic_auth`, `/digest_auth`, `/download_secure`: HTTP authentication (admin/admin) → listed as *needs a login*; the
  links to them must **not** be broken links.
- `/login` → `/secure`: a login form (tomsmith / SuperSecretPassword!). Login tests are skipped in safe mode unless you
  add the credential (see settings).
- `/upload`, `/forgot_password`: they submit forms → skipped in safe mode (data creation / submissions).
- `/geolocation`, `/javascript_alerts`, drag-and-drop: browser permissions and dialogs; little to verify generically.

**Settings**: New project URL `https://the-internet.herokuapp.com/`. Setup & scope → Edit scope → **Max pages 60**
(the site has ~45 example pages; 25 would leave many out). Everything else default.
Optional: Add credential → Login form → Username `tomsmith`, Password `SuperSecretPassword!`, Login page URL
`https://the-internet.herokuapp.com/login`, Success URL contains `/secure`.

---

## 2. saucedemo.com (Swag Labs) – twice

Sources: the users listed on the login page; published bug reports, e.g.
[manual-testing-portfolio](https://github.com/db-akyol/manual-testing-portfolio). Front-end only: the cart and orders
live in the browser; nothing is stored on a server.

**Known defects**
| User | Defect | Expected finding |
|---|---|---|
| problem_user | every product shows the same wrong picture (a "404 dog") | **not detectable** generically (the image loads fine); visual check only |
| problem_user | 3 of 6 products cannot be added to the cart | a defect if a test adds those items and checks the cart badge; else needs review |
| problem_user | sorting does not change the order | a defect if a sort test checks the order (sort observed during discovery) |
| problem_user | typing in *Last Name* changes *First Name*; checkout blocked | checkout: see "not tested" |
| all users | an order can be completed with an empty cart | needs a checkout flow; see "not tested" |
| all users | checkout accepts names made of spaces only | same |
| standard_user | none deliberately (besides the two above) | **should be clean** apart from generic a11y/SEO |

**Not tested / blocked**
- The checkout form has no `method` and is submitted by script: the platform now treats it as **data-creating**, so in
  safe mode the checkout is **skipped** ("would create data"). Because saucedemo stores nothing on a server, you may
  tick **Allow tests that create data on production** for these two projects only, to reach the checkout defects.
- Login attempts with wrong passwords: skipped in safe mode (that is fine).

**Settings (one project per user)**
- New project URL `https://www.saucedemo.com/`, name e.g. "Pilot – saucedemo standard_user".
- Setup & scope → Credentials → **Add credential**: Name `standard_user` (or `problem_user`), Type **Login form
  (username + password)**, Username `standard_user` (or `problem_user`), Password `secret_sauce`, Login page URL
  `https://www.saucedemo.com/`, Success URL contains `/inventory.html`, Use for environment: the default environment.
  Click **Test login**.

---

## 3. practicesoftwaretesting.com (Toolshop) – the buggy version

Source: [testsmith-io/practice-software-testing](https://github.com/testsmith-io/practice-software-testing),
folder `sprint5-with-bugs` and its `testSessions/listOfBugs.md` (90+ planted bugs).

**Use the deliberately buggy version: `https://with-bugs.practicesoftwaretesting.com`** (its API is at
`https://api-with-bugs.practicesoftwaretesting.com`).

**Known defects the platform can plausibly observe** (ids from listOfBugs.md)
| Id | Page | Defect | Expected finding |
|---|---|---|---|
| 3 | Category | "Chainsaw" category leads to a 404 | broken link / page answers 404 |
| 28, 30 | Overview | broken Toolshop logo and magnifying-glass images | images audit: broken images |
| 29 | Overview | the Home link goes to the contact page | navigation test: URL mismatch (likely needs review, as the expected URL is the link's own) |
| 31, 33, 34 | Overview | typos "Contakt", "Sorth", "Serch" | not detectable without a spec |
| 2 | Category | sort works in reverse | a defect only if a sort test checks the order |
| 27 | Overview | price-range filter does nothing | possibly, through the filter state change |
| 42 | Product | typo "Reltded products" | not detectable without a spec |
| 43 | Product | "Add to cart" shows an error although the item was added | a defect if the error message is observed after adding |
| 60 | Contact | list shows "Error 101", "Error 202" | not detectable without a spec |
| 85, 86 | Links, checkout labels | contrast 4.26:1 and 3.94:1 | accessibility: color-contrast |
| 87–91, 93 | Login, checkout, product, search | missing form labels | accessibility: label |
| 92 | Products | missing image alt text | accessibility: image-alt |
| 94 | Overview | no fieldset around filter groups | not an axe "serious" rule; may not be reported |
| 11 | Checkout | Next button has no text | accessibility: button-name (checkout only reachable with a cart) |

**Should be clean or not observable**: cross-browser layout (4–6, 35, 48, 49: Chromium only by default), API
security bugs (71–83: no API testing in this pilot), password storage (39), email templates (84).

**Not tested / blocked**: login and account pages need the credential below; registration, checkout and contact
submissions create data → skipped in safe mode; invoices need orders.

**Settings**
- New project URL `https://with-bugs.practicesoftwaretesting.com/`.
- Setup & scope → Edit scope → **Allowed domains**: `with-bugs.practicesoftwaretesting.com` **and**
  `api-with-bugs.practicesoftwaretesting.com` (the page loads all its data from the API host; without it every page
  would be empty). Max pages 40.
- (Since bug 50 the API host no longer has to be added by hand: the pages' requests to it are allowed automatically.)
- Credential: Login form, Username `customer@practicesoftwaretesting.com`, Password `welcome01`, Login page URL
  `https://with-bugs.practicesoftwaretesting.com/#/auth/login` (with `#/`: `/auth/login` is a 404), Success URL contains `/account`.

---

## 4. automationexercise.com

No published defect list. The site carries **heavy advertising** (Google ads, full-page "vignette" interstitials that
add `#google_vignette` to the address) and, in some regions, a consent dialog.

**Expected**: ad requests are outside the allowlist and are blocked or recorded as third-party noise; they must not
fail tests. Product listing, product detail, category and brand pages, cart (client-side), contact form, test-cases
and API-list pages. Possible real findings: accessibility (the template has many icon links), SEO, performance (page
weight), broken links. Nothing here is a known defect, so **every confirmed defect must be checked by hand**.

**Not tested / blocked**: signup/login create accounts → skipped; contact form (file upload, creates a message) →
skipped; checkout → skipped (needs an account). "Delete Account" is destructive and is never clicked.

**Settings**: New project URL `https://automationexercise.com/`; defaults. No credential (creating an account on the
live site is data creation). Optional: create an account yourself in a browser, then add it as a Login form credential
(Login page URL `https://automationexercise.com/login`, Success URL contains nothing).

---

## 5. books.toscrape.com

A web-scraping sandbox: 1,000 books in 50 categories, 50 catalogue pages, static HTML, no forms, no login. Its banner
says prices and ratings are random. **No deliberate defects are documented.**

**Expected**: discovery samples the book pages (one template, ~1,000 found, a few sampled) and the category and
catalogue pages, and says so in the report. The "Add to basket" buttons do nothing on this site; a test expecting a
basket would be *needs review*, not a defect. Any confirmed defect is unexpected and must be checked by hand.

**Settings**: New project URL `https://books.toscrape.com/`; defaults (Max pages 25; Pages sampled per page template 3).

---

## 6. OWASP Juice Shop (local, non-production)

Source: [Pwning OWASP Juice Shop](https://pwning.owasp-juice.shop/) (challenge list). A deliberately insecure shop,
running on this machine only.

**Address**: the platform reaches it at **`http://juice-shop:3000`** (that is the URL to give the project). You can open
it yourself at `http://localhost:3001`. Start it with `docker-compose --profile pilot up -d juice-shop`.

**Known defects the platform can plausibly observe**
| Challenge | Expected finding |
|---|---|
| DOM XSS in the search box (input is written into the page as HTML) | security: script executed (the probe now uses an `<img onerror>` marker) |
| Error Handling (e.g. `/rest/...` errors with stack traces) | error-page test: technical details shown, if such a URL is reached |
| Missing security headers (e.g. no Content-Security-Policy) | security-headers audit (only *recommended* headers may be missing; check) |
| Score Board hidden route `/#/score-board` | not linked: discovery should **not** find it (that is fine) |
| Exposed `/ftp` directory, `/metrics` | not linked from pages: not found by a crawler (fine) |
| Accessibility issues (icon buttons, contrast) | accessibility audit |

**Overlays**: a welcome dialog ("Dismiss") and a cookie banner ("Me want it!") must be handled and recorded.

**Settings**
- New project URL `http://juice-shop:3000/`, name "Pilot – Juice Shop (local)".
- Settings → Live-site safety → **Environment type: development** (needs an admin). On a non-production target login
  attempts, security probes and data creation run without the production limits; purchases still need **Allow completing
  purchases or payments (never on production)**: tick it, as Juice Shop's payments are fake.
- **Test email address**: e.g. `qa@juice-sh.op`.
- Credential (optional, to test the signed-in shop): register a user yourself at `http://localhost:3001/#/register`,
  then Add credential → Login form, Login page URL `http://juice-shop:3000/#/login`, Success URL contains `/#/search`.

---

## Platform risks to watch during the pilot

Predicted from the documentation above; the scorecards check each one.
1. Pages behind HTTP authentication (the-internet) reported as broken links or audited as pages. *Fixed before the
   pilot; see the bug list.*
2. Script-driven forms (saucedemo, Toolshop, Juice Shop) treated as read-only by safe mode. *Fixed before the pilot.*
3. DOM XSS missed because `<script>` inserted as HTML never runs. *Fixed before the pilot.*
4. Random content (the-internet) turned into confirmed defects instead of needs review / intermittent.
5. Ad interstitials (automationexercise) covering pages or changing the address.
6. Single-page apps (saucedemo, Toolshop, Juice Shop) mapped incompletely.
7. A site whose data comes from another host (Toolshop API) looking empty if that host is not allowed.

## Bugs found by the pilot

| # | Found on | Problem | General fix | Status |
|---|---|---|---|---|
| 1 | preparation (the-internet docs) | Links to pages behind HTTP authentication (401/403) counted as broken links; such pages were mapped and audited like normal pages (8 false findings in a fixture) | 401/407 (and 403 with a login challenge) = "needs a login": recorded as protected pages, listed under Not tested, never broken | fixed |
| 2 | preparation (saucedemo docs) | Forms without a `method` attribute treated as read-only (GET), so safe mode would run script-submitted forms on live sites | no method = unknown = data-changing (search and filter forms excepted) | fixed |
| 3 | preparation (Juice Shop docs) | Script-injection probe used only `<script>`, which never runs when a page inserts input as HTML: DOM XSS missed | probe also carries a harmless `<img onerror>` marker | fixed |
| 4 | the-internet RUN-29 | Trailing slashes were removed from addresses; `/add_remove_elements/` became `/add_remove_elements`, a 404: 7 false defect tests, 6 false causes | addresses keep their trailing slash | fixed |
| 5 | the-internet RUN-29 | **Safety:** file uploads were not counted as creating data; a sample file was uploaded to the live site 3 times (within the form-submission cap) | an upload step is data creation (skipped on production unless allowed) | fixed |
| 6 | the-internet RUN-29 | A popup closed by a `<p>Close</p>` (not a button) stayed open (`/entry_ad`); an AI test failed because of it | text close controls that are clickable are recognised | fixed |
| 7 | the-internet RUN-29 | Images judged before they finished loading on a slow host: the working `avatar-blank.jpg` reported broken (likely) | wait until every image has settled (max 10 s) | fixed |
| 8 | the-internet RUN-29 | Link and image audits ran on the first 8 pages only: documented broken links on `/status_codes` (and dead links on `/disappearing_elements`, `/hovers`) were never checked | link and image audits on every page template, then the other sampled pages, up to 30 | fixed |
| 9 | the-internet RUN-29 | An AI test for a page that does not exist (`/contact`) was approved in bulk | opening a page discovery never found (and of no known template) needs individual review | fixed |
| 10 | the-internet RUN-29 | Report wording: a 404 page headed "Images fail to load"; "Images fail to load: image fails to load"; internal names "dcl_ms"; element ids in titles ("Dropdown 'E-0082'") | errors win over the audit that saw them; plain labels with values; visitor names for controls | fixed |
| 11 | the-internet RUN-29 | Pages that timed out during discovery were not listed under Not tested; download links logged as errors | listed under Not tested with the reason; downloads recorded as files | fixed |
| 12 | the-internet RUN-30 | Page checks were named after the page title; on a site where every page has the same title, 28 of 30 link checks (and most accessibility, performance and SEO checks) were dropped as duplicates | when pages share a title the check name adds the address | fixed |
| 13 | the-internet RUN-30 | The limit of 8 tests per test condition also cut the per-page audits, so at most 8 pages could get link checks | rule-based page audits are bounded by the generator (60 pages), not by that limit | fixed |
| 14 | the-internet RUN-30 | Link checks covered the first 30 pages in discovery order; `/status_codes` was 39th; pages linking to the 404s discovery itself reached were not preferred | pages linking to a page discovery found broken come first; limit 60 | fixed |
| 15 | the-internet RUN-30 | An AI test "no console errors on /javascript_error" passed: the page's own error was treated as background noise because discovery had already seen it | a test that only opens pages and checks them reports the errors a page always has, like the built-in page-load tests | fixed |
| 16 | the-internet RUN-30 | False defect "tinymce is not defined": the platform blocked the TinyMCE script from its CDN | static files from other hosts load automatically (GET only, no trackers); a script error on a page where the platform blocked a script is not counted | fixed |
| 17 | saucedemo RUN-31 | **Logged-in pages were marked as public** (the app checks the session in the browser, the server answers everyone the same), so every test ran signed out on the login screen; their passes checked the login page | each page found while signed in is also opened as a signed-out visitor; sent to the login screen = needs login | fixed |
| 18 | saucedemo RUN-31 | App pages served with HTTP 404 (static host) were treated as error pages: no page-load, link or image checks | pages the app clearly shows are tested; the 404 status is one Low finding for the site | fixed |
| 19 | saucedemo RUN-31 | The cart (an icon link without href) and the checkout steps (reached by buttons and a form) were not discovered | clickable links without href are explored; a form step is filled with sample values and submitted under the guard that blocks any data-changing request (never login, password, payment, search, newsletter or contact forms); screens reached by completing a step do not count as a deeper link level | fixed |
| 20 | saucedemo RUN-31 | Font and CDN hosts were blocked; the user had to allow them one at a time and re-run discovery | loaded automatically in one pass (setting "Load fonts, styles, scripts and images from other hosts automatically", on by default); the report lists them | fixed |
| 21 | the-internet RUN-29/30 | Passes that check less than their title claims | at validation: a "links"/"images" claim gets the matching audit; a step whose description contradicts its action is corrected (unchecked) or sent to review (404 via assert_http_ok, a non-address in assert_url); a claimed submission with no submit step goes to review; a test that checks only "no errors" is retitled | fixed |
| 22 | Pilot 2 the-internet (discovery 1) | The host timed out: discovery mapped 0 pages but the job said "succeeded", the AI was still asked to analyse an empty map, and generation then said "run discovery first" | a discovery with no pages fails with a plain reason; no AI call on an empty map; generation repeats the reason | fixed |
| 23 | Pilot 2 the-internet | A sleeping or overloaded host failed the very first page load and discovery gave up | the start page gets one more, longer try | fixed |
| 24 | Pilot 2 RUN-32 | Images still downloading on a slow host were judged broken (avatar-blank.jpg, forkme png) | images still loading after the wait are "not judged" | fixed |
| 25 | Pilot 2 RUN-32 | A 30 s performance "defect" measured the host's 503 error loads | loads answered with a server error are dropped; none left = no verdict (environment) | fixed |
| 26 | Pilot 2 RUN-32 | Dead pages (/about/ 404) got regression tests of their own, duplicating the broken link on the page that links to them | no regression test for an error page | fixed |
| 27 | Pilot 2 RUN-32 | "Verify there are no broken image links" was held for review (the word "broken") | negated phrases are ignored by the claim check | fixed |
| 28 | Pilot 2 RUN-33 | Re-generating after a new discovery kept every older rule-based test (made with the old rules) | untouched rule-based tests the new discovery no longer produces are retired (disabled, reason recorded); people's and AI tests are never touched | fixed |
| 29 | Pilot 2 RUN-33 | **False Critical**: accessibility scans audited the host's 503 error page ("frame has no title", "no lang") | no audit verdict on a page answered with 5xx/429 | fixed |
| 30 | Pilot 2 RUN-33 | Steps on the host's error page failed with "element not found" and became test issues | a failure while the page answered 5xx/429 is an environment problem | fixed |
| 31 | Pilot 2 RUN-33 | In-page links to missing sections (#edit, #home) reported as Medium | Low: the link goes nowhere, nothing breaks | fixed |
| 32 | Pilot 2 saucedemo RUN-34 | Tests naming a UI item ("'Open Menu → Dynamic Catalog' shows …") or opening /dynamic-catalog-spinner.html were held for "never opens the catalog page" (store-specific path list) | quoted UI names are not page claims; a page counts by its address or by the kind discovery gave it | fixed |
| 33 | Pilot 2 saucedemo RUN-34 | Checkout step 2 never discovered: the form's submit was taken to be "Cancel" (the first plain button) instead of the "Continue" submit input | explicit submit controls win, in extraction and in the element mapping | fixed |
| 34 | Pilot 2 saucedemo RUN-34 | **Signed-in pages marked public again**: the signed-out browser check stopped at the crawl's time budget, after the HTTP check had already cleared them; their tests would run signed out | the HTTP check can only add "needs login"; the browser check always finishes (bounded by count); unchecked pages keep "needs login" | fixed |
| 35 | Pilot 2 saucedemo RUN-34 | **False High defect** "Reset App State empties the cart": discovery's own "Add to cart" click left the cart full for the next exploration path | each exploration path starts from the page's storage as it was on arrival | fixed |
| 36 | Pilot 2 saucedemo RUN-34 | Load-time "defects" (12.8 s DOM ready) measured the test machine's connection (~10 KB/s), not the site | the audit measures the download speed of the page's larger files; below 200 KB/s timings are not judged (weight and request count still are) and the report says so | fixed |
| 37 | Pilot 2 saucedemo (re-run) | A transient DNS failure was reported as "outside the target allowlist" and refused the run; it also held generated tests as out of scope | DNS lookups retried; refusals say why (DNS, address range or allowlist) | fixed |
| 38 | Pilot 2 saucedemo (re-run) | Approval used the scope verdict stored at validation time, so a test held during a DNS failure stayed blocked | approval re-checks scope at the moment of approval | fixed |
| 39 | Pilot 2 (2026-10-04) | **Data loss**: pytest started from the project root imported the app before the tests' settings, fell back to the real database and the integration fixture dropped it | no default DATABASE_URL; pytest refuses to run outside backend/; tests use a role with no access to the real database; a backup before every test run; daily backups | fixed |
| 40 | Pilot 3 saucedemo run 1 | Every form on a checkout page counted as a payment: step 1 (name, postcode) was skipped as "would complete a purchase", hiding its validation defects; "Finish", the real purchase, was not recognised | a checkout form pays only with card fields, a pay-style submit or a payment frame; final actions on a checkout page (Finish, Place order, Pay…) are purchases | fixed |
| 41 | Pilot 3 saucedemo run 1 | Purchase skips were listed as "5 other tests" under Not tested | named "purchases or payments (never on production)" | fixed |
| 42 | Pilot 3 saucedemo run 1 | Script validation ("Error: First Name is required") was never observed, so no test checked empty or spaces-only input | discovery submits a form empty (data-changing requests blocked) and records the message; tests for the empty form and for spaces-only values (inferred: a failure is "needs review") | fixed |
| 43 | Pilot 3 fixture (shopapp) | A "Continue opens step 2" test reached by completing a form only clicked Continue on the empty form: a false defect | such navigation tests fill the form first | fixed |
| 44 | Pilot 3 saucedemo run 2 | **Every test ran signed out**: a session the site had ended after 10 minutes was reused from the platform's 30-minute cache | a cached session is reused only if none of its cookies has expired, and is never cached past its earliest cookie | fixed |
| 45 | Pilot 3 saucedemo run 2 | The stored session's origin and cookie metadata were registered as secrets: the site's address became "[REDACTED]" in every result and the report counted 0 of 9 pages tested | only cookie and storage values are secrets | fixed |
| 46 | Pilot 3 saucedemo run 2 | Buttons named like submits ("Continue Shopping", "Checkout") used up the production form-submission limit (5) although discovery saw them change nothing | controls discovery clicked without any data-changing request are not submissions | fixed |
| 47 | Pilot 3 saucedemo problem_user run 1 | Missed "typing in Last Name changes First Name": discovery filled in every field, the page still said "Last Name is required", and nothing recorded it; the only full-submit test checked "no errors" and passed | discovery records the message a completely filled-in form still shows; a test then checks a filled-in form is not rejected as incomplete | fixed |
| 48 | Pilot 3 saucedemo problem_user run 2 | A form test that failed while opening the page (45 s timeout) was never retried, because tests that submit forms are "never retry" | such a test may be retried when it failed before its first click, key press or upload (nothing was sent) | fixed |
| 49 | Pilot 3 Toolshop run 1 | **Whole site reported as blocked by bot protection**: Cloudflare's passive bot-management script (/cdn-cgi/challenge-platform/scripts/jsd/) on the normal page was read as a challenge | only real challenge tokens count, and vendor markup only on an interstitial page (few controls, little text) | fixed |
| 50 | Pilot 3 Toolshop (before run 2) | The pages load all their data from a sister host (api-with-bugs.…); with only the target host allowed they would be empty and the login (posted to the API host) would fail: a dashboard user gets stuck | the pages' own requests to hosts of the same registered domain are allowed (never page visits), listed in the report; setting "Let pages reach the site's own sister hosts" | fixed |
| 51 | Pilot 3 Toolshop run 2 | 23 tests held: a goto to a client route (/#/contact) was read as the home page ("observed on /#/contact, not on /") | the validator keeps client routes | fixed |
| 52 | Pilot 3 Toolshop run 2 | A shop without product markup (no schema, no recognised quantity field) was "not a store": cart tests held | a visible add-to-cart control next to a price marks a shop (several languages) | fixed |
| 53 | Pilot 3 Toolshop run 2 | Page coverage folded client routes into the home page ("2 of the 2 discovered pages" with 14 mapped) | client routes count as pages in coverage and cause labels | fixed |
| 54 | Pilot 3 Toolshop run 2 | Accessibility and SEO audits ran on a server 404 page (the wrong login address) | error pages are never audited as pages | fixed |
| 55 | Pilot 3 Toolshop run 2 | A login page address answering HTTP 404 failed with "Locator.fill: Timeout" | "The login page … answers HTTP 404 … check the login page address" | fixed |
| 56 | Pilot 3 automationexercise run 1 | **The home page reported as a broken link** on 6 pages: the site sends unknown addresses to its home page, so the "not-found page" fingerprint was the home page | the fingerprint is not used when it matches a real page | fixed |
| 57 | Pilot 3 automationexercise run 1 | API endpoints answering 405 (another method) reported as broken links and mapped as pages; JSON labelled text/html mapped as pages | 405 is not broken; 405 responses and JSON bodies are recorded as endpoints, not pages | fixed |
| 58 | Pilot 3 automationexercise run 1 | Ad-network scripts (googlesyndication…) loaded as "static files" and counted in page weight | advertising hosts stay blocked like trackers | fixed |
| 59 | Pilot 3 automationexercise run 1 | A shop with prices in plain text ("Rs. 500") was not a store (cart tests held), although the site kind was "store" | prices in text count; a store-kind site has a store | fixed |
| 60 | Pilot 3 automationexercise run 2 | Rule-based tests kept their old steps when a later discovery built the same check differently: the home page stayed a "broken link" after bug 56 was fixed (platform fixes never reached existing projects) | a rule-based test no person edited gets the new steps as a new version ("refreshed") | fixed |
| 61 | Pilot 3 automationexercise run 2 | **False defect** "Add to cart → Continue Shopping filters the list to 37 items": a carousel's own changes were taken for a filter | a filter effect must still hold 1.5 s later | fixed |
| 62 | Pilot 3 automationexercise runs 1–2 | **False defect** "'Kids' link scrolls to the #Kids section": accordion toggles (href="#Kids", data-toggle) tested as scroll links | disclosure toggles and links to hidden sections are not scroll links | fixed |

## Scorecards

### the-internet – RUN-2026-000029 (before fixes 4–11)
- Known defects found: `/broken_images` (asdf.jpg, hjkl.jpg), `/javascript_error`. Missed: `/status_codes` 404/500
  links, `/disappearing_elements` and `/hovers` dead links (bug 8). `/forgot_password` 500: not tested (safe mode, correct).
- False confirmed defects: 6 causes on `/add_remove_elements` (bug 4); `avatar-blank.jpg` "broken" (bug 7, check by hand).
- Plausibly real, check by hand: home color contrast (45 elements); `/upload` file input without a label and low
  contrast; home missing meta description; home DOM ready 3.6 s / LCP 3.6 s (median of 3, slow host).
- Weak passes: "Verify broken images handling" (checks text only), "Verify checkbox form submission" (nothing is
  submitted), "Verify links on Disappearing Elements" (passes only when the random fifth link shows).
- Needs review 4 (fair: three intermittent 503s from the host, one nonsense AI URL check); test issues 6 (all AI-written;
  fair; one caused by bug 6, one should have been refused by bug 9).
- Site changed: a sample file uploaded 3 times (bug 5). No logins, no other submissions.
- Time: discovery 14 min, generation 3 min, run 8.4 min, analysis + report 18 s. AI: 11 calls, ~70k tokens, $0.0165.

### the-internet – RUN-2026-000030 (after fixes 4–11)
- 59 tests: 34 passed, 7 defect tests (7 causes), 7 needs review, 2 test issues, 9 skipped (safe mode). Score 73 C,
  "Release with caution". Consistency clean.
- Known defects found: `/broken_images` (asdf.jpg, hjkl.jpg), `/javascript_error`. Also `/tinymce` "tinymce is not
  defined" (a real script error on the site). Missed: `/status_codes` 404/500, `/disappearing_elements` and `/hovers` dead
  links: link checks ran on 2 pages only (bugs 12–14). Discovery itself reached `/about/`, `/contact-us/`, `/portfolio/`,
  `/gallery/`, `/users/1-3` (all 404).
- False confirmed defects: none. Fixes 4 and 7 confirmed (no `/add_remove_elements` or `avatar-blank.jpg` findings).
- Real, check by hand: home contrast (45 elements), `/floating_menu` contrast (1 element), home has no meta description.
- Weak or wrong passes: TC-0001 "no console errors on /javascript_error" passed (bug 15); TC-0010 "broken image links
  return 404" uses a page-OK check that ignored the known 404s (fixed by 15); TC-0004 checks console only; TC-0027
  "links on Disappearing Elements" checks visibility, not that the links work.
- Needs review 7: 3 intermittent 503s from Heroku (fair); TC-0015 key press (`fill` does not press a key; fair); TC-0016
  and TC-0021 external link URL (TC-0021 expects the URL to contain "Elemental Selenium": really a test issue); TC-0003
  asserts "disabled" for "unchecked" (really a test issue).
- Test issues 2 (fair): TC-0008 types text into a number field; TC-0020 hover target matched 5 hidden links.
- Not tested: accurate. Timed-out pages (`/horizontal_slider`, `/jqueryui`) and protected pages listed; discovery hit
  its 900 s budget (59 of 116 addresses mapped) and says so.
- Site changed: nothing created. One empty login-form submission (validation check, 1 of 5 allowed); uploads and
  forgot-password correctly skipped (fix 5 confirmed).
- Time: discovery 15.2 min (budget reached), generation 4 min, run 5.7 min, analysis + report 18 s.
  AI: 14 calls, ~92k tokens, $0.0214.

### saucedemo standard_user – RUN-2026-000031 (before fixes 17–20)
- 60 tests: 37 passed, 8 defect tests (4 causes), 7 test issues, 4 skipped (login attempts, safe mode). Score 83 C.
- **Not a valid run**: the inventory and product pages were not known to need login, so every test ran signed out
  and ended on the login screen (bug 17). The 37 passes for inventory/product pages checked the login page.
- Findings: missing nosniff and clickjacking headers (real, server headers); no `<h1>` (real: saucedemo has none);
  no visible keyboard focus on the login page (real, check by hand).
- Test issues 7: all caused by bug 17 (inventory controls not found on the login screen). Not fair to the tests.
- Not tested: cart and checkout were never discovered (bug 19), so missing from the map entirely.
- From the blocked font host (fonts.gstatic.com, 213 requests) and error reporting (events.backtrace.io, 134): no
  finding. Fonts only change how text is drawn (fallback font); layout and contrast passes were measured with the
  fallback font. Error reporting is a third-party data request and stays blocked.
- Site changed: nothing (no logins during the run, no forms submitted).
- Time: discovery 2 runs (user re-ran after allowing hosts), run 2.1 min. AI: 7 calls, ~65k tokens, $0.0142.

### saucedemo standard_user – Pilot 3 (2026-10-05), 2 runs used
- Run 1 (RUN-2026-000001): no false defects, no test issues, nothing to review. Real: missing security headers, no
  visible keyboard focus on the login page, low contrast on one page, no `<h1>`. Cart and every checkout step discovered;
  signed-in pages correctly marked. Checkout step-1 validation skipped as a "purchase" (bug 40).
- Run 2 (RUN-2026-000002): every test ran signed out (bug 44) and addresses were redacted (bug 45); 21 test issues.
- Unresolved: "an order can be completed with an empty cart" needs the final purchase step, which safe mode never runs
  on production (by design: listed under Not tested). Spaces-only names: the test now exists (bug 42) but was not run
  (bug 46); bugs 40–46 are verified by the fixture suite, not yet on the live site.

### saucedemo problem_user – Pilot 3 (2026-10-05), 2 runs used
- Found: 3 of 6 products cannot be added to the cart (badge never shows the item); sorting does not change the order
  (two tests); names made only of spaces accepted (needs review: inferred rule). Real generic findings as for
  standard_user. No false defects in either run; one fair test issue (an AI logout test with the menu closed).
- Missed in run 1: "typing in Last Name changes First Name" (bug 47, fixed). Run 2 generated the new test but its page
  timed out and it was not retried (bug 48, fixed): **unresolved on the live site**, verified by the fixture.
- Not detectable as expected: every product shows the same wrong picture.

### practicesoftwaretesting (with bugs) – Pilot 3 (2026-10-06/07), 2 runs used
- Run 1: the whole site was reported as behind bot protection (bug 49, fixed); nothing tested.
- Run 2 (RUN-2026-000037): found the planted broken images (broken.png) and the planted accessibility defects (unnamed
  selects, missing labels, missing alt text, low contrast); the data API host worked automatically (bug 50). Real generic
  findings: security headers, meta description, headings. One fair test issue, one needs review (a category link).
- Wrong in run 2, fixed after: 23 tests held by bug 51, cart tests held by bug 52, page coverage (bug 53), audits of a
  404 page (bug 54). The login failed because the pilot used the wrong login address (`/auth/login`; this document was
  wrong, now corrected): the signed-in area was not tested.
- **Unresolved**: signed-in area (wrong address, no runs left); the Chainsaws category's client-side "not found" view is
  not detected (no HTTP error); the Home link that opens Contact, the reversed sort, the inactive price filter and the
  misleading "add to cart" error were not reached, mostly because of bugs 51–52.

### automationexercise – Pilot 3 (2026-10-07), 2 runs used
- Real findings (checked against the pages): unnamed icon buttons and links, low contrast on most pages, a form field
  without a label, no `<h1>`, http resources on https pages, page weight over budget (3.6 MB), no visible keyboard
  focus, unknown addresses answer with the home page instead of a not-found page.
- Run 1: false broken links (the home page, bug 56; API endpoints, bug 57), API endpoints mapped as pages (bug 57),
  ads loaded as static files (bug 58), shop not recognised (bug 59). All gone in run 2 except the home page (bug 60).
- Run 2: false defects from a carousel (bug 61) and an accordion (bug 62); 5 test issues (AI tests on a product grid
  and a checkout modal). Bugs 60–62 are fixed and covered by the apishop fixture, **not verified on the live site**.
- Not tested by design: sign-up, login, contact form and checkout (they create data or log in; safe mode on production).

## Pilot summary (2026-10-04 to 2026-10-07)

| Site | Runs | Right at the end | Wrong or unresolved at the end |
|---|---|---|---|
| the-internet | 2 + 1 failed discovery (host down) | every known defect found: broken images, script error, status-code links, dead links on Disappearing Elements and Hovers; HTTP-auth pages listed as needing a login | load timings measured on a slow host and a false Critical on the host's 503 page (both fixed after, bugs 29, 36; not re-verified) |
| saucedemo standard_user | 2 | run 1 clean: no false defects; cart and every checkout step discovered; real header, focus, contrast and heading findings | run 2 ran signed out (bugs 44–46, fixed, not re-verified); "order with an empty cart" needs the final purchase, never run on production (by design) |
| saucedemo problem_user | 2 | cart items that cannot be added, broken sorting, spaces-only names (needs review); no false defects | "Last Name overwrites First Name": the new test exists (bug 47) but timed out in run 2 (bug 48): unverified on the live site |
| practicesoftwaretesting (bugs) | 2 (first blocked by a false bot-wall) | planted broken images and planted accessibility defects found; data API reached automatically | signed-in area not tested (wrong login address in this document, now corrected); Chainsaws client-side not-found view, wrong Home link, reversed sort, inactive price filter not reached |
| automationexercise | 2 | real accessibility, page-weight, mixed-content and soft-404 findings; ads blocked; API endpoints not treated as pages | false defects from stale tests, a carousel and an accordion (bugs 60–62, fixed, not re-verified) |

Bugs found by the pilot: 62 (all fixed generally, each with a fixture or unit check). Also seen and not investigated:
the run number jumped from RUN-2026-000003 to RUN-2026-000036 after the database was rebuilt (the counter is kept
outside the database); harmless but worth a look.
