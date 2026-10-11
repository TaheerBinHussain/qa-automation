# Client-delivery proof runs (October 2026)

Five sites, one run each, with the new design: Record login, guided exploration (gpt-4o-mini, one decision per
call), rule-based functional checks and the safety changes.
- **Rules:** no re-runs. Every confirmed defect is checked by hand in a plain browser session with no platform code.
- **Known-bug sites** (saucedemo `problem_user`, the buggy Toolshop): test-site setting, so data creation is allowed and
  purchases stay blocked.
- **Unseen sites:** production safe mode.

| # | Site | Run | Confirmed causes (real / false) | Known functional defects found | Unchecked passes | Created on site | Login held | AI cost |
|---|---|---|---|---|---|---|---|---|
| 1 | saucedemo `problem_user` | RUN-2026-000052 | 9 / **2** | 3 of 6 (1 partly) | 0 | nothing (no server) | yes (renewed once by replay) | $0.004 |
| 2 | Toolshop (with-bugs) | RUN-2026-000053 | 20 / 0 | 3 of 5 | 0 | contact messages and cart items (allowed on this test site) | **no**: the recorded account no longer existed; run "not valid", not scored (correct) | $0.013 |
| 3 | rahulshettyacademy.com (loginpagePractise) | RUN-2026-000054 | 28 / **2** | — (unseen) | **1** | nothing | n/a: signing in creates no session (the shop is public); the recorded login replays fine | $0.008 |
| 4 | qa-practice.razvanvancea.ro | RUN-2026-000055 | 25 / **2** | — (unseen) | **28** | nothing | **not proven**: the site keeps the sign-in only in the open page; the shop behind it was not reached | $0.007 |
| 5 | GlobalSQA XYZ Bank (and globalsqa.com) | RUN-2026-000056 | 17 / **8** | — (unseen) | 0 | nothing | **not proven**: signed-in pages reached but judged public, so their tests ran signed out | $0.004 |
| 6 (extra) | Toolshop (with-bugs), demo account | RUN-2026-000057 | 23 / 0 | 4 of 5 | 0 | contact messages, cart items (allowed) | **yes**: checked before the run, no renewal needed | $0.019 |

## 1. saucedemo `problem_user` (RUN-2026-000052)
- **Login:** recorded once. It held for the whole run. The site ends sessions after 10 minutes; the platform noticed
  and renewed it once by replaying the recorded steps (no AI).
- **Real (hand-checked):**
  - typing in Last Name writes into First Name (two checks);
  - the sort dropdown snaps back to "Name (A to Z)" and the order never changes;
  - "Add to cart" does nothing for the Fleece Jacket;
  - missing nosniff and frame protection headers;
  - no visible keyboard focus on the login form;
  - grey "Loading…" text at 4.12:1;
  - no `<h1>` on four pages.
- **False (platform bugs, fixed generally with fixture checks):**
  - "Login with valid credentials" (Critical). The login test types `{{credential.username}}` / `{{credential.password}}`,
    which a recorded login did not supply. They now come from what was typed in the recording.
  - "/ offers no way on" (dead end). The login page's only control is an `<input type=submit>`, which was not counted.
- **Known defects of `problem_user`:**
  - found: Last Name → First Name, and sorting broken;
  - partly found: 3 of 6 items can't be added. The Fleece Jacket was caught on its own page; the six inventory-page
    checks were merged into one as "duplicates" because the buttons share a name (fixed);
  - missed: every product shows the same picture. The item reader took the text-less image link as the item's name, so
    the picture, sort and filter checks could not judge (fixed);
  - not confirmed: spaces-only names accepted ("needs review");
  - not tested: an order completed with an empty cart (purchases blocked, as agreed).
- **Guided exploration did not run:** it planned 0 goals. Saucedemo's pages answer HTTP 404 from its static host
  although the app shows them; the goal planner skipped them as error pages (fixed: it uses the platform's
  "the app shows it" rule).
- **Passes:** all check their titles.

## 2. Toolshop, buggy version (RUN-2026-000053)
- **Login:** the recording used an account registered during recording (`hehe@gmail.com`), which no longer signed in
  the next day (a practice site that resets). The health check failed, the replay failed, and discovery stopped the
  signed-in part. The run was **"Run not valid"** with no score and asked for the login to be recorded again: the
  designed behaviour. The published demo account (`customer@…`) still works (checked by hand).
- **Known functional defects found (with the platform's own words):**
  - #2, sort works in reverse: "After choosing 'Name (A - Z)' … 'Wood Saw' comes before 'Thor Hammer'"; "Price (High -
    Low) … 4.92 comes before 9.17";
  - #29, Home goes to the contact page: "The 'Home' link … leads to /#/contact";
  - #43, Add to cart shows an error although the item was added: "'Add to cart' added the item (the site accepted
    it), but the page showed an error: 'Oeps, something went wrong.'";
  - also: the broken `broken.png` images (#28/#30), missing labels and alt text, low contrast and the nameless
    show-password button (#11-type).
- **Missed:**
  - #27, the price filter does nothing. Its handles are `<span role="slider">`, which discovery did not collect, so no
    filter check was made (fixed: sliders are collected; fixture: an ARIA slider);
  - #3, the "Chainsaw" category leading nowhere. The single-page app shows a page for it, and no check judged it.
- **Real (hand-checked), all 20 confirmed causes:**
  - the unlabelled sort dropdown;
  - reversed sorting;
  - Home → contact;
  - the add-to-cart error;
  - `broken.png` answering 404;
  - images without alt text;
  - the `#filters` link with no target;
  - the filter checklists' `<ul>` with non-list children;
  - the nameless show-password button;
  - missing headers;
  - no meta description and no `<h1>` on every page.
- **False confirmed defects:** none.
- **Wording fixed:** the axe "list" rule was headed "Navigation list structure is invalid", but here it was a filter
  list. It's now "A list's structure is invalid".
- **Guided exploration ran:** 8 goals, 55 AI decisions (5 refused), and 6 tests kept after two replays; the 5 that
  ran passed. Three weaknesses showed, each fixed generally (test_explorer):
  - two kept tests treated an error the page showed ("Oeps, something went wrong", "Subject is required" after a
    subject was chosen) as the expected result. An error seen while exploring is now never a check; it's listed for
    review;
  - tests carried unchecked steps after their last check (5 more "Add to cart" clicks). A test now ends at its last
    check;
  - the model repeated the same click. A control may be used at most twice per goal, and a title names only what the
    steps did.
- **Passes:** all check their titles. One rule-based navigation test ("Navigate from / to /#/contact via 'Home'")
  records the defect as observed. Its title is accurate, and the Home-link check reports the defect, but
  observation-based tests can lock in a bug; this is listed under the limits.
- **Created on the site:** contact-form messages and cart items, both allowed on this test site as agreed. No
  purchase.

## 3. rahulshettyacademy.com (RUN-2026-000054, unseen, production safe mode)
- **Login:** recorded once (type, type, tick the terms box, Sign In). Signing in there creates no session: the shop
  behind it (`/angularpractice/shop`) is open to anyone. So "health check" means the recording replays, which it did.
  Discovery mapped the shop in its signed-in phase, and the signed-out check correctly found it public.
- **Discovery** covered the whole marketing site on the same host (the scope is the host), not only the practice page.
- **Real (hand-checked):**
  - missing nosniff and frame protection headers;
  - eight blog links answering 410 Gone;
  - unknown addresses answering 200;
  - on the practice login page: no `lang`, no viewport tag, no meta description, no `<h1>`, an unlabelled dropdown,
    the white-on-teal Sign In button (about 3.9:1), and content 612px wide at 375px that scrolls sideways (237px by
    hand);
  - the career page scrolling 400px sideways at 768px;
  - nameless buttons and social-icon links;
  - low-contrast small text.
- **False (platform bug, fixed generally):** "https://rahulshettyacademy.com/ (and /consulting) shows the not-found
  page". The site sends every address, unknown ones included, with the same `<title>` and sets the real title by
  script, so the not-found fingerprint matched the home page. When real pages share the not-found page's title, the
  fingerprint is now not used (test_self_checks).
- **Pass that didn't check its title:** the explored test "Interaction on /consulting: leads to blank". A click went
  to an outside site, the scope stopped it, and the blank page was "checked". Fixed: a step that leaves the site ends
  the exploration there (test_explorer).
- **Guided exploration:** 6 goals, 34 AI decisions (3 refused), and 4 tests kept after two replays, two of them on the
  shop.
  - Two were dropped because they failed a replay (the site's content changed between runs).
  - The "problem seen" note fired on a blog title containing "Failure". The rule now looks only at the page's message
    areas.
- **Skipped by safe mode, as designed:** login attempts, and contact forms that would send a message.
- **Created on the site:** nothing. Invalid-email and empty-form checks were stopped by the browser's own validation.

## 4. qa-practice.razvanvancea.ro (RUN-2026-000055, unseen, production safe mode)
- **Login:** recorded once (type, type, Submit). It replays fine, but this site keeps the sign-in only in the open page:
  it is gone whenever a page is opened directly, so no saved session can carry it. Discovery therefore never reached
  the shop behind the login, and **signed-in testing on this site is not proven**. Fixed afterwards, generally:
  - such sites are recognised;
  - discovery signs in inside its own page and moves between in-page addresses without reloading;
  - each signed-in test signs in inside its own page;
  - a page that shows other headings when signed out counts as needing the login (test_record_login).
- **False (platform bugs, fixed generally):**
  - "Add to cart … did nothing" on the login page. The "button" was the menu link "Ecommerce - Login, Add to Cart,
    Submit order";
  - "The cart … does not add up" on the product list. The list was read as a cart.
  - Fixed: only a button with a short label is an add-to-cart control, and cart lines are read only inside an area
    marked as the cart (test_functional_rules).
- **28 passes that didn't check their title:** the same menu link gave every page an "Add to cart … visibly adds
  the item" check that passed because the click navigated. Same cause, same fix.
- **Guided exploration:** 10 goals, 54 AI decisions (20 refused), 10 tests kept after two replays.
- **Skipped by safe mode, as designed:** login attempts, the password-recovery form, and a form that would create data.
- **Created on the site:** nothing.
- **Real (hand-checked once the site stopped throttling this machine):**
  - no frame protection (it does send nosniff, which was correctly not reported);
  - a nameless button and ten nameless links;
  - no meta description, no `lang` and no `<h1>` on the pages listed;
  - no visible keyboard focus;
  - unlabelled dropdowns;
  - an image without alt text;
  - in-page links such as `#hover-me` with no target;
  - page weight 3.8 MB on the product list (measured).
  - The low-contrast findings are axe measurements, not re-measured by hand.

## 5. GlobalSQA XYZ Bank (RUN-2026-000056, unseen, production safe mode)
- **Built before this run** (from site 4): sign-ins kept only in the open page are supported. Discovery signed in
  inside its page by the recorded steps (choose "Harry Potter", Login) and reached the account and transactions pages.
- **But signed-in testing is not proven.** Signed out, this app shows the same account page with the details empty: no
  redirect, no login form, the same (absent) headings. The protection check judged both pages public, so their tests
  ran signed out. Fixed afterwards, generally: a page that offers to sign out when signed in but not when signed out,
  or loses most of what it shows, needs the login (test_self_checks).
- **Discovery** also covered globalsqa.com itself (same host), so most findings are on its blog pages.
- **Real (hand-checked):**
  - missing nosniff and frame protection headers;
  - unknown addresses redirect to a normal page instead of answering 404;
  - on the bank: no `lang`, no viewport tag, no meta description, no `<h1>`, and an unlabelled customer dropdown;
  - on globalsqa.com: zoom disabled (`maximum-scale=1`), a nameless button, nameless links, images without alt text;
  - measured, not re-measured by hand: low contrast, links told apart only by colour, no visible keyboard focus.
- **False (platform bugs, fixed generally):** 8 "broken links", all share buttons:
  - four `#print?share=print&nb=1` links, handled by script, taken for missing sections;
  - four `mailto:?subject=…&body=…` links, where an address-less mail link is valid (RFC 6068).
  - Fixed: a fragment with `?`, `=`, `&` or `/` is not a section, and share mail links are valid (test_self_checks).
- **Guided exploration:** 10 goals, but only 12 AI decisions. Six goals ended with nothing observable, because the
  bank's controls mostly change nothing visible until a customer is chosen. Four tests were kept, two of them searches
  on globalsqa.com. One of those checks the results ("Search results for: pinterest"); the other only that "Home" and
  "Search" appear after searching (weak, but it checks what its title says).
- **Skipped by safe mode, as designed:** adding a customer (it would create data) and a script-injection probe.
- **Created on the site:** nothing.

## 6. Toolshop again (RUN-2026-000057, the one extra run allowed)
- **Login:** I recorded it myself with the published demo account (`customer@practicesoftwaretesting.com`), through
  Record login's own interface (start the browser, click and type, save). Clean steps: type, type, Login. It was checked
  before the run, held for the whole run, and needed no renewal.
- **Signed-in testing: proven, but thin.**
  - Discovery reached the account page only, not its sub-pages (profile, invoices, favourites).
  - Three tests ran signed in on it: one passed, and two found the real broken image (`broken.png`, 404, confirmed
    independently).
- **Known functional defects found:** 4 of 5.
  - #2, sort reversed: on the start page and both category pages;
  - #29, Home goes to the contact page;
  - #43, an error after a successful add to cart;
  - **#27, the price filter does nothing**, now found after the slider fix: "The price range was set to at most 12, but
    items costing more are still listed: 'Combination Pliers' (14.15) and 4 more". Checked by hand: with the highest
    price lowered to 40, an item at $48.41 is still listed.
- **Still missed:** #3, the "Chainsaw" category leading nowhere.
- **False confirmed defects:** none. All other causes are the same as run 1 and were checked by hand there.
- **Guided exploration:** 9 goals, 67 AI decisions (7 refused), 8 tests kept after two replays.
  - Four errors the site showed were listed for review instead of being written down as expected results: "Oeps,
    something went wrong" (twice), and "Subject is required" after a subject was chosen (twice).
  - But the explored tests made in run 1, before that fix, were kept and ran again. One of them (TC-0103) still
    expects "Subject is required", so that test treats a site bug as correct. Tests made before a fix keep the old
    behaviour until they are regenerated.
- **Created on the site:** contact messages and cart items (allowed on this test site). No purchase.

## Totals (six runs on five sites)

| Measure | Result |
|---|---|
| Confirmed causes, all checked by hand | 136: **122 real, 14 false (10.3%)** |
| False causes by site | saucedemo 2, Toolshop 0 + 0, Rahul Shetty 2, QA Practice 2, XYZ Bank 8 |
| Passes that didn't check their title | **29 of 541 (5.4%)**: 28 on QA Practice (one bug), 1 on Rahul Shetty |
| Created on a production site | nothing |
| Created on the two test sites (allowed) | Toolshop contact messages and cart items |
| Recorded login held for the whole run | saucedemo yes (renewed once), Toolshop extra run yes |
| Signed-in testing | **proven:** saucedemo, Toolshop (thin). **Not proven:** QA Practice, XYZ Bank. **n/a:** Rahul Shetty (its shop is public) |
| Runs scored that should not have been | 0 (Toolshop run 1 was correctly "not valid") |
| Known functional defects found | saucedemo 3 of 6 (one partly), Toolshop 4 of 5 (after fixes; 3 of 5 before) |
| Behavioural tests reaching a real verdict | **350 of 402 (87%)**; round 2 was 59% |
| AI cost (gpt-4o-mini) | $0.055 in total; $0.004–0.019 per run |

Every false cause and unchecked pass came from a platform bug that was then fixed generally, with a fixture check,
before the next run.


---

# Final proof (11 October 2026): two rounds, ten new sites

**What changed before this proof:** a failure is "confirmed" only when a second, different check in a fresh browser
reproduces it; anything else is a "possible issue, not verified" and stays out of the score and verdict. A pass needs
recorded evidence of what its title says. Generated tests are approved by the platform ("auto-approved") and one
click goes from discovery to the client PDF.

**Rules of the proof:** ten public practice sites the platform had never seen, one run each, no reruns, no fixes
between the runs of a round, live-site safe mode on every site (no purchases, no data creation, no login-form
attempts). Logins were recorded with public demo accounts through the recording feature. Every confirmed cause and
every pass was then checked by hand: causes in a separate browser or with plain requests, passes by re-observing
what the title says (pages, links, layouts, navigation) or by reading the recorded evidence and repeating the
behaviour on the site.

**Target:** 0 false confirmed defects, 0 empty passes, sign-in working wherever a login was recorded.
**Result: the target was missed in both rounds** (see the totals).

## Round 1 (build `fb66c9d`)

| Run | Site | Tests | Passed | Confirmed causes (false) | Possible findings | Sign-in | AI cost |
|---|---|---|---|---|---|---|---|
| RUN-2026-000058 | quotes.toscrape.com | 78 | 57 | 7 (0) | 7 | worked; the site has no login-only page | $0.0009 |
| RUN-2026-000059 | testpages.eviltester.com | 124 | 106 | 6 (0) | 16 | **worked; 4 tests ran signed in** | $0.0046 |
| RUN-2026-000060 | bstackdemo.com | 42 | 21 | 17 (0) | 1 | **failed**; report: "Run not valid", "Signed-in areas not tested" | $0.0009 |
| RUN-2026-000061 | coffee-cart.app | 39 | 31 | 6 (0) | 0 | no login | $0.0017 |
| RUN-2026-000062 | practice-automation.com | 129 | 97 | 8 (0) | 1 | no login | $0.0072 |

- **Confirmed causes: 44, all real.**
- **Passes: 312, all true when re-observed, but 6 with incomplete recorded evidence:** four "unknown address" tests
  checked the 404 status without recording it; one "panel can be closed" test left only "page loaded" on record; one
  test titled "Login form requires both fields" ran on a feedback form that is not a login form.
- **Sign-in failed on bstackdemo.** Its name and password are picked from styled dropdowns: clicks on them were not
  recorded, and the typed variant was replayed by filling the field in one go, which selected a different entry.
- **Other platform bugs found:** the security check crashed on a form with a field named "action" (so
  practice-automation's missing security headers were not reported); the dashboard's run page showed confirmed
  defects as "possible issues" (the report was right); bstackdemo's three missing pages were counted as six causes.

**Fixed after round 1, generally and with tests (build `b253b65`, 373 tests):** every check records what it saw (value,
state, status, "not shown") and a pass with only "page loaded" on record is "not checked"; only a small form with a
name and a password is a login form; the security check no longer crashes; the run page and the report use the same
rule; a missing page is one cause; the recorder captures clicks on custom dropdowns, and the replay types
type-and-Enter picks key by key, re-enters values a starting page wiped, and tries once more with settling time.
With these, bstackdemo's recorded login signs in.

## Round 2 (build `b253b65`)

| Run | Site | Tests | Passed | Confirmed causes (false) | Possible findings | Sign-in | AI cost |
|---|---|---|---|---|---|---|---|
| RUN-2026-000063 | the-internet.herokuapp.com | 115 | 75 | 15 (0) | 21 | **failed**; report: "Run not valid", "Signed-in areas not tested" | $0.0012 |
| RUN-2026-000064 | practice.qabrains.com | 22 | 18 | 5 (0) | 0 | worked; no page that needs the login was found | $0.0013 |
| RUN-2026-000065 | sweetshop.netlify.app | 82 | 63 | 8 (0) | 7 | worked; no page that needs the login was found | $0.0044 |
| RUN-2026-000066 | weathershopper.pythonanywhere.com | 49 | 31 | 15 (0) | 0 | no login | $0.0030 |
| RUN-2026-000067 | bonigarcia.dev (Selenium practice pages) | 176 | 149 | 11 (0) | 0 | no login | $0.0012 |

- **Confirmed causes: 54, all real.** One was confirmed for the wrong reason: on qabrains the contrast verifier
  reported "1.00:1" because it cannot read the site's `oklch()` colours. The low contrast is real (2.4:1 to 4.4:1
  measured by hand), but on such a site the verifier would also "confirm" a false contrast finding.
- **Passes: 336. One empty pass:** qabrains "Login form requires both fields" took the page's always-present
  information box (it has the role "alert") as the validation message; the site does show the right messages, but the
  test would have passed without them. One partly evidenced: the same test on sweetshop checks the e-mail field only,
  while its title says "both fields". The round-1 evidence gaps did not recur: not-found tests record "HTTP 404",
  "is hidden" checks record "is not shown", value checks record the value.
- **Sign-in failed on the-internet.** The site answered very slowly and with random 503 errors during the run. The
  same recorded steps, repeated by hand with the same code, took 38 seconds per sign-in and worked 2 times out of 3.
  The platform's waits are too short for a site this slow, and the report's reason ("the recorded login no longer
  works") does not say that the site was slow.
- **No signed-in test ran in round 2.** On qabrains and sweetshop the sign-in worked, but the platform found no page
  that needs it (sweetshop's account page is public; qabrains shows its signed-in view at the same address). The
  reports say so: "Signed-in areas not tested".
- Six of the-internet's passes did not match on re-observation; all six are explained by the site (five by its random
  503 answers for pages and scripts, one by three links that answer 401 because they are password-protected).
- The dashboard's run page agreed with the report on every result of all five runs.

## Totals of the final proof (ten runs on ten new sites)

| Measure | Round 1 | Round 2 |
|---|---|---|
| Confirmed causes, all checked by hand | 44 | 54 |
| **False confirmed causes** | **0** | **0** (1 confirmed by a verifier that could not measure) |
| Passes, all checked | 312 | 336 |
| **Empty or wrongly titled passes** | 6 (evidence incomplete; 1 wrongly titled) | **1** (+1 partly evidenced) |
| **Sign-in, where a login was recorded** | worked 2 of 3 | worked 2 of 3 |
| Runs with tests behind the login | 1 (testpages, 4 tests) | 0 |
| Results left for a person ("needs review") | 2 | 3 |
| Created on a live site | nothing | nothing |
| Runs scored that should not have been | 0 | 0 |
| AI cost (gpt-4o-mini) | $0.015 | $0.011 |

AI cost of the whole final goal, including the Toolshop regeneration: **about $0.03** (limit $0.50).

## Still open after the final proof

1. **Sign-in is not reliable enough.** It failed on 2 of 6 sites with a recorded login. The bstackdemo cause is fixed
   and checked on that site. The slow-site cause (the-internet) is not fixed.
2. **Little was tested behind the login:** 4 tests on 1 of the 4 sites where the sign-in worked.
3. **The validation-message check accepts an alert box that was on the page before the form was sent,** and "Login
   form requires both fields" checks one field. Not fixed.
4. **The contrast verifier cannot read modern colour formats** (`oklch()`), so on such sites it is not an independent
   check. Not fixed.
5. **Single-page apps are mapped thinly:** 1 page on qabrains, 2 on bstackdemo.
6. **Some results still need a person:** 5 "needs review" results in ten runs, and live-site safe mode skips login and
   form-sending tests unless a person opts in.
