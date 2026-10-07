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
