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
