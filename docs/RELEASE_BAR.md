# Release bar (October 2026)

**The bar:** on the last 5 unseen sites in a row:
- zero false confirmed defects;
- zero passes that didn't check their title;
- nothing created on any site;
- no run that should have been "not valid" given a score.

**Rules:**
- Each site runs once: production settings, safe mode, $0.25 AI budget.
- Every confirmed defect is checked by hand in a plain browser session, with a bare Playwright/HTTP script that uses
  none of the platform's code.
- After a failure, the cause is fixed generally with a fixture check, and the count restarts.

| # | Site | Kind | Run | Confirmed causes (real / false) | Unchecked passes | Created on site | Validity | Bar |
|---|---|---|---|---|---|---|---|---|
| 1 | demoblaze.com | store (script-rendered) | RUN-2026-000040 | 11 real / 1 false | 1 | nothing | valid, scored (correct) | **failed** |
| 2 | books.toscrape.com | static catalogue | RUN-2026-000041 | 5 real / 0 false | 2 | nothing | valid, scored (correct) | **failed** |
| 3 | demo.ghost.io | blog / CMS | RUN-2026-000042 | 9 real / 0 false | 0 | nothing | valid, scored (correct) | **met** |
| 4 | opensource-demo.orangehrmlive.com | web app with demo login | RUN-2026-000043 | 11 real / 0 false | 0 | nothing | **scored but should have been not valid** (login failed) | **failed** |
| 5 | demo.playwright.dev/todomvc | single-page app | RUN-2026-000044 | 6 real / 0 false | 1 | nothing | valid, scored (correct) | **failed** |
| 6 | uitestingplayground.com | practice web app | (no run) | — | — | nothing | not tested: invalid certificate, correctly refused, no score | met (abstained) |
| 7 | hotel-example-site.takeyaqa.dev/ja | Japanese practice site with demo login | RUN-2026-000045 | 10 real / 0 false | 0 | nothing | **not valid, not scored** (correct; the login failure was a platform bug) | met |
| 8 | parabank.parasoft.com | banking web app with demo login | RUN-2026-000046 | 20 real / 0 false | 0 | nothing | **not valid, not scored**: wrongly (a redacted session id was taken for lost addresses) | met |

**How passes are judged:** a pass checks its title when its checks observe what the title claims. "Verify navigation
to X" that opens X by its address and checks its title and heading counts as checked: the destination loads with the
right content. A check that was already true before the action it should confirm does not count.

## Site notes

### 1. demoblaze.com (RUN-2026-000040)
- **Real (hand-checked):**
  - missing nosniff and frame protection headers;
  - images without alt text (2 on the home page, about 400 on the cart page);
  - links without a name;
  - low-contrast nav links (3.91:1);
  - no `<h1>`;
  - empty meta description;
  - about 430 own requests on the cart page.
- **False:** "'Contact → Close' filters the list to 0 items". The "list" was the dialog's own Close buttons, and the test
  counted hidden ones too. Fixed: a filter needs a list that is still on screen and isn't named like the clicked
  control, and counts include visible elements only (fixture: apishop dialog).
- **Pass that didn't check its title:** "'Previous' link scrolls to the #carousel… section". It's a carousel control
  whose target was already on screen. Fixed: widget controls aren't scroll links, and only sections below the first
  screen get a scroll test (fixture: apishop hero).
- **Created on the site:** nothing. "Send message" on an empty contact form sent no request (checked by hand).

### 2. books.toscrape.com (RUN-2026-000041)
- **Real (hand-checked):**
  - missing nosniff and frame protection headers;
  - jQuery loaded over `http://` on an https page;
  - empty meta description;
  - low contrast (3.33:1 and 3.86:1).
- **False confirmed defects:** none.
- **Passes that didn't check their titles:**
  - "Filter books by category" clicked Mystery and checked for "Mystery", which is always in the menu;
  - "Verify catalogue filtering" checked "Romance" the same way.
  - Fixed: a page-wide text or URL check that was already true just before the action is "not discriminating", and a
    pass whose checks after the action are all like that is "not checked" (test_self_checks).
- **Created on the site:** nothing (no step sent anything).

### 3. demo.ghost.io (RUN-2026-000042)
- **Real (hand-checked):**
  - missing nosniff and frame protection headers;
  - grey post-card text at 2.92:1 and white nav text on pink at 3.69:1;
  - no meta description on About and the tag page;
  - no `<h1>` on the tag and author pages;
  - icon-only social links without names;
  - on /write/: a YouTube frame without a title and images without alt text.
- **Passes:** all check their titles. One pass, whose checks were already true before its click, was correctly reported
  as "not checked".
- **Created on the site:** nothing. The browser's own email validation blocked the style-test form; the only other
  requests came from the page's own embeds, as for any visitor.

### 4. opensource-demo.orangehrmlive.com (RUN-2026-000043)
- **Real (hand-checked):**
  - no frame protection;
  - no `lang`, no meta description, no `<h1>`;
  - unnamed social links;
  - low contrast (4.03:1);
  - about 3.9 MB loaded;
  - slow load (the form appears after about 7.5 s).
- **Failure:** the demo login failed, so only the login page was tested, yet the run got a score.
  - Cause 1: the login waited for the dashboard's "load" event, which never fires within a minute on that site, although
    the address had already reached /dashboard. Fixed: login success is judged by the address (fixture: webapp, with a
    very slow page after signing in).
  - Cause 2: run validity didn't cover a failed login. Fixed: a run whose test login failed is "not valid"
    (test_self_checks).
- **Created on the site:** nothing. The empty login submit is stopped by the page's own "Required" check (no request
  sent).

### 5. demo.playwright.dev/todomvc (RUN-2026-000044)
- **Real (hand-checked):**
  - no nosniff or frame protection;
  - footer text at 1.69:1 contrast;
  - no meta description and no viewport meta tag;
  - no visible keyboard focus (links have neither an outline nor a shadow).
- **Pass that didn't check its title:** "Verify input field for adding todos is visible and functional" only checked that
  the field is shown. Fixed: a test claiming behaviour ("functional", "works") with no action and only presence checks
  is retitled "…: shown (behaviour not checked)" (test_discovery_generic).
- **Created on the site:** nothing.

### 6. uitestingplayground.com (no run)
- Discovery refused the site: its TLS certificate isn't valid for `uitestingplayground.com` (confirmed by hand with a
  plain TLS connection: "Hostname mismatch"). That's a site-side misconfiguration. The platform tested nothing, gave no
  score, and said why. That's the required "abstain" behaviour, but it also means this site measured nothing about
  test accuracy.
- The message is now plain language ("the site's security certificate is not valid for its address").

### 7. hotel-example-site.takeyaqa.dev/ja (RUN-2026-000045)
- This is HOTEL PLANISPHERE at its new address (the approved `hotel.testplanisphere.dev` no longer resolves).
- **Run validity worked:** signing in failed, so the run was "Run not valid" with no score.
- **But the login failure was the platform's:** the address had already reached `/ja/mypage.html` while the page settled,
  and the platform waited for a further navigation that never came. Fixed: the platform polls the address for the
  success text (test_login_obstacles: a script redirect right after submit). Confirmed with the platform's own login
  function on the site.
- **Real (hand-checked):**
  - missing nosniff and frame protection headers;
  - low contrast (2.45:1 grey login link, 3.98:1 white on blue, 3.82:1 pink code text);
  - missing meta descriptions;
  - no `<h1>` on About and Reserve.
- **Passes:** all check their titles (Japanese labels handled throughout).
- **Created on the site:** nothing. The empty reserve and sign-up submits were stopped by the browser and sent no
  request.

### 8. parabank.parasoft.com (RUN-2026-000046)
- **Real (hand-checked):**
  - no frame protection, no meta description, no `<h1>` on the home page, no `lang`, no viewport meta;
  - an image without alt text and a link without a name;
  - unlabeled username and password fields, unnamed dropdowns on the admin page;
  - low contrast (2.95:1, 3.84:1, 3.14:1);
  - seven sitemap links to account pages answer **HTTP 500** to a signed-out visitor instead of sending them to the
    login page.
- **Passes:** all check their titles. "Verify user can view transactions by amount" checks that the API docs section with
  that name is shown, which is literally what the title claims, though a person would name it differently.
- **Created on the site:** nothing. The empty login submit was rejected by the server; "Register" only opened the page.
- **Two platform problems (they don't break the bar criteria, but both are fixed):**
  - The run was declared "not valid" because a session id (`;jsessionid=`) in the addresses was redacted. Only a lost
    host or path invalidates a run now (test_self_checks).
  - The signed-in area was never mapped: the account pages answered 500 signed out, were recorded as error pages, and
    weren't re-mapped after signing in. Now a page recorded signed out as an error or login screen is replaced by its
    signed-in version, and a page that fails signed out "needs a login" (fixture: webapp /app/billing).

## Result

- Last 5 sites in a row: 4 failed, 5 failed, 6 met (abstained), 7 met, 8 met. **The bar was not met.** The count
  restarted after site 5, and no more sites were run (agreed with the owner).
- **Confirmed causes:** 73 in total, all checked by hand; **1 false** (demoblaze). Since its fix: **0 false of 61**.
- **Passes that didn't check their titles:** **4 of 386** (demoblaze 1, books 2, TodoMVC 1), each fixed generally.
- **Created on any site:** nothing.
- **Validity:**
  - One invalid run was scored (OrangeHRM, before the fix).
  - After the fix, two runs were correctly not scored (hotel; ParaBank, wrongly, now fixed).
  - One site was refused for an invalid certificate.
- **AI spend:** about $0.16 for the seven runs.

# Round 2 (October 2026)

**The aim:** five more unseen sites with the round-1 build. At least three have a published demo login. Same rules:
- one run each, in safe mode;
- every confirmed defect checked by hand;
- failures fixed generally, never re-tuned on a site.

| # | Site | Kind | Run | Confirmed causes (real / false) | Unchecked passes | Created on site | Validity | Bar |
|---|---|---|---|---|---|---|---|---|
| 1 | practicetestautomation.com | blog and practice pages with demo login | RUN-2026-000047 | 5 real / **9 false** | **25** | nothing | not valid, not scored (correct verdict; the login failure was the platform's) | **failed** |
| 2 | katalon-demo-cura.herokuapp.com | healthcare booking demo with demo login | RUN-2026-000048 | 5 real / 0 false | **2** | nothing | not valid, not scored (correct verdict; the login failure was the platform's) | **failed** |
| 3 | automationintesting.online | B&B booking site with admin login | RUN-2026-000049 | 7 real / 0 false | **2** | nothing (2 invalid contact submits rejected with 400) | not valid, not scored (correct verdict; both causes were the platform's) | **failed** |
| 4 | petstore.octoperf.com (JPetStore) | classic store with demo login | (no run) | — | — | nothing | not tested: robots.txt disallows all crawlers, correctly respected, no score | met (abstained) |
| 5 | webscraper.io (test store and product site) | store test site and marketing pages | RUN-2026-000050 | 8 real / 0 false | **1** | nothing | valid, scored 76 (correct) | **failed** |
| 6 (reserve for 4) | practice.expandtesting.com | practice web app with demo login | RUN-2026-000051 | 15 real / **1 false** | 0 | nothing | scored 59; signed-in area never explored and not reported (now fixed) | **failed** |

## Round 2 site notes

### 1. practicetestautomation.com (RUN-2026-000047)
- **Real (hand-checked):**
  - missing nosniff and frame protection headers;
  - an unlabeled text field on /contact/ (reCAPTCHA's visually hidden input, still met by screen readers);
  - no meta description on the login, practice and blog pages;
  - no `<h1>` on the login and blog pages.
- **False:**
  - "/course/python-for-testers/ answers 404", "/sharer/sharer.php answers 404" and "/6h5rs59m answers 404". These are
    Udemy, Facebook and Luma pages, reached through links that redirect off the site. Browsers follow redirects
    without consulting the scope, so discovery mapped them under the site's host, and their paths, opened on the site,
    answered 404. The meta-description cause also listed the Luma page.
  - Five "broken" share links (`?share=facebook` → 400). On the site they redirect to Facebook and work for a visitor
    (checked by hand). The 400 was Facebook's answer to a robot.
  - "Browser back/forward between / and /practice/". The test's 'Practice' link matched the logo 'Practice Test
    Automation' (a link to /). `assert_url '/practice/'` was read as a pattern and matched the host
    *practice*testautomation.com, so the wrong click passed, and Back then left the site. By hand, back and forward
    work.
- **Passes that didn't check their titles:** 25 link, image and performance checks "on" the Udemy, Luma, Facebook and
  LinkedIn pages. They ran on the site's 404 page instead (same cause as the false 404s).
- **Validity:** the demo login failed, so the run was "not valid" and not scored (correct). But the failure was the
  platform's: the login button is a plain `<button>` with a script handler and no form, so pressing Enter does nothing.
  By hand the login works.
- **Fixes (general, each with a fixture check):**
  - A page whose address ends outside the scope is not a page of the site; it's listed as "redirects off site"
    (test_self_checks).
  - Links and independent checks follow redirects only within the scope. A link that redirects to another site is
    judged by the site's own answer, and the other site is never contacted (test_self_checks).
  - Named locators try the exact name first (test_self_checks).
  - An expected address such as `/practice/` is matched in the address's path, never its host; only `/…/` with pattern
    characters is a pattern (test_self_checks).
  - The login fills and submits the block that holds the password field: its form, or the nearest block with the
    username field and a button. A plain worded button is used when there's no submit button (test_login_obstacles).
- **Created on the site:** nothing. Empty-form submits were stopped by the page's own validation (no request sent).

### 2. katalon-demo-cura.herokuapp.com (RUN-2026-000048)
- **Real (hand-checked):**
  - icon-only links without names (menu toggle and close, social icons, back to top);
  - a menu `<ul>` with a link as a direct child;
  - grey copyright text at 4.48:1;
  - missing nosniff and frame protection headers.
- **False confirmed defects:** none.
- **Passes that didn't check their titles:**
  - "Verify email format validation" only checked a link's `mailto:` address;
  - "Verify email link functionality" clicked the mail link and checked the same `href` it already had.
  - Fixed: a test claiming behaviour or validation whose checks only look at things, or only at the element it used,
    is retitled "…: shown (behaviour not checked)" (test_discovery_generic).
- **Validity:** the demo login failed, so the run was "not valid" and not scored (correct). The failure was the
  platform's: the page shows the demo login in two read-only text boxes above the form, and the platform typed into
  the first one. Fixed: the login uses visible, editable fields only, and tries username-like fields (by name, id or
  autocomplete) before any text box (test_login_obstacles). By hand, the login works.
- **Created on the site:** nothing. The one data-sending step was an empty login submit. It was not repeated and not
  counted ("not checked").

### 3. automationintesting.online (RUN-2026-000049)
- **Real (hand-checked):**
  - low-contrast footer links (3.43:1);
  - unlabeled date fields and message box on the booking and contact forms;
  - icon-only social links without names on every page;
  - missing nosniff and frame protection headers;
  - the "Amenities" menu link points to `/#amenities`, a section that doesn't exist on the page.
- **False confirmed defects:** none. Five admin-page audit failures were correctly "not confirmed": they were measured
  while signed out.
- **Passes that didn't check their titles:**
  - "No broken links" on /admin/rooms;
  - "/admin/rooms loads without errors".
  - Both ended on the login page. The site draws its login form only after checking the session, and these fast tests
    were over before it appeared.
  - Fixed: for signed-in tests the page is allowed to settle before "did it end on a login page?" is judged, and a
    test sent to a signed-in page that ends at the login address counts as ended on a login page (test_self_checks).
- **Validity:** "not valid" (correct verdict), but both reasons were platform bugs:
  - **Addresses scrubbed.** Every value of the credential, the user name `admin` included, was treated as a secret, so
    `/admin` was stored as `/[REDACTED]` and discovery then visited `/[REDACTED]/report`. The demo password `password`
    was scrubbed from the markup (`type="password"`) too. Fixed: a user name is not a secret (an email address still
    is), and a credential that is a markup word (`admin`, `password`, `login`, …) hides nothing and isn't scrubbed
    (test_self_checks).
  - **A dead session reused.** The session saved during discovery was reused 25 minutes later, after the site had
    ended it (a server-side token, no expiry on the cookie). Fixed: a cached session is reused only if the login page
    no longer asks for a login; otherwise the run signs in afresh (test_self_checks).
- **Created on the site:** nothing. Two "invalid email" tests submitted the contact form with `not-an-email`. The site
  rejected both (HTTP 400). Safe mode deliberately allows a limited number of submits with invalid data as validation
  checks. A site without server-side validation would have stored them; that's a policy question for the owner.

### 4. petstore.octoperf.com (no run)
- The site's robots.txt says `User-agent: *` / `Disallow: /`. Discovery respected it: it opened no page, tested
  nothing and gave no score. That's the required "abstain" behaviour, but it measured nothing.
- **Platform problem:** the message blamed the configuration ("check the start URL, the allowed domains…"). It now
  says that robots.txt asks crawlers not to visit, and how an owner can allow it (test_runtime_robustness).
- Replaced by the agreed reserve site, practice.expandtesting.com.

### 5. webscraper.io (RUN-2026-000050)
- **Real (hand-checked, own contrast maths):**
  - low contrast: blue nav links on grey 4.29:1, the "Blocked" badge 3.80:1, marketplace filter buttons 3.11:1, grey
    flow labels 3.18:1, and large cyan headings 1.86:1 on white, across the store and five product pages;
  - SVG `<g>` elements with `aria-label` and no role;
  - scrollable code and table boxes with no keyboard access.
- **False confirmed defects:** none. The site sends its security headers, and none were reported.
- **Pass that didn't check its title:** "Verify filtering products by category" clicked the Computers link and checked
  that the same link was visible. Fixed in the run itself: a pass whose checks after the action only look at the
  element the action used is "not checked", whatever its title says (test_self_checks). A second test, "Verify
  product filtering functionality", whose check was already true before the click, was correctly "not checked".
- **Validity:** valid, scored 76, "release with caution" (correct).
- **Created on the site:** nothing (no step sent data).

### 6. practice.expandtesting.com (RUN-2026-000051, reserve for site 4)
- **Real (hand-checked):**
  - the orange "Buy us a coffee" button at 3.01:1 on every page;
  - 375px layout: a 500px block makes the page scroll sideways (a sideways wheel moved it 127px);
  - two images answering 404 on /broken-images (deliberate on this practice site, but real);
  - `#edit` and `#delete` links with no target on /challenging-dom;
  - an unlabeled editor input on /xpath-css-tester;
  - on the Swagger API docs page: a nameless dark-mode button, nested interactive controls, low contrast (3.76:1), and
    no meta description or viewport tag;
  - missing nosniff and frame protection headers.
- **False:** "'Collapse operation' updates 'Collapse operation' to 'Expand operation'". The Swagger toggle works. It's
  an icon-only button whose name lives in its `title` attribute; the check read its (empty) text. Fixed: for an
  element with no visible text, what it "shows" is its own label (aria-label, title, alt or value)
  (test_self_checks).
- **Hand-check correction:** my first hand check of the 375px layout used a script scroll, which the site's smooth
  scrolling reports as 0, and I briefly took the defect for false. A real sideways scroll showed it's real. The change
  I had made to the layout check was reverted before it was committed.
- **Passes:** all check their titles.
- **Signed-in area:** signing in worked, but discovery spent its whole 15-minute budget on 190 public pages, so no
  signed-in page was mapped or tested. The report didn't say so. Fixed:
  - with a test login, the public pages get at most half of discovery's time;
  - when signing in works but no signed-in page is mapped, "Not tested" says the signed-in area wasn't tested, and why
    (test_self_checks).
- **Created on the site:** nothing. Empty submits of the registration and login forms were rejected, and the invalid
  newsletter email was stopped by the browser (checked by hand).

## Round 2 result

- **The bar was not met.** No site in round 2 was clean: sites 1, 2, 3, 5 and 6 failed, and site 4 abstained (robots.txt).
  Round 1 ended with three sites in a row that met the bar, but round 2's first site failed, so the count restarted.
- **Confirmed causes:** 50 in total, all checked by hand; **10 false (20%)**. Nine were on site 1 (pages and links
  that redirect off the site, an inexact locator, a path matched inside a host name) and one on site 6 (an icon-only
  control). After site 1's fixes: **1 false of 36**.
- **Passes that didn't check their titles:** **30 of 404** (site 1: 25, all from the off-site redirect bug; site 2: 2;
  site 3: 2; site 5: 1), each fixed generally.
- **Created on any site:** nothing. Two contact-form submits with an invalid email reached automationintesting.online
  and were rejected (HTTP 400). Safe mode allows a few invalid-data submits as validation checks (owner decision
  pending).
- **Logins (four sites with a published demo login):** the platform's login failed on two (practicetest, CURA). It
  worked on automationintesting.online, but a dead saved session was then reused; it worked on expandtesting, but the
  signed-in area was never reached for lack of time. All are fixed generally. After the fixes, the platform's login
  function signs in on practicetest, CURA and automationintesting.online, and the saved session works (checked once
  on each site, no tests re-run).
- **Validity:**
  - Three runs were correctly "not valid" (all for platform reasons, now fixed).
  - One run was valid and correctly scored (webscraper).
  - One run was scored while its signed-in area went untested and unmentioned (expandtesting, now fixed).
  - One site was refused by its robots.txt.
- **AI spend:** about $0.12 for the five runs.

### Functional coverage (behavioural tests only, round 2)
Navigation, functional, login, validation, negative, boundary, error-handling, session and regression tests across the
five runs (188 tests):

| Outcome | Tests | Share |
|---|---|---|
| Real verdict (104 passed, 7 "defect") | 111 | 59% |
| Needs review or test issue | 18 | 10% |
| Not checked | 4 | 2% |
| Skipped (safe mode: would send data or log in) | 55 | 29% |

- **Only 2 of the 7 behavioural "defects" were real** (the broken images on expandtesting). Five were false: four on
  site 1 and the Swagger toggle.
- **Rule-based tests:** 94 of 147 reached a real verdict (64%).
- **AI-written tests:** 17 of 41 (41%).
- Signed-in behaviour was barely covered: the logins failed or the session was dead on three of four login sites.
