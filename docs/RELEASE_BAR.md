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
